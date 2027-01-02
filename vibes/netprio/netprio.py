import json
import os
import signal
import sys

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QDoubleValidator, QFont, QIcon, QKeySequence, QShortcut
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

import theme
from icons import Icons
from widgets import DOWN, MEBIBYTE, OTHERS_DOWN, OTHERS_UP, UP, Graph, Priority, Share, Switch, bits, octets, short, size, sized

HERE = os.path.dirname(os.path.abspath(__file__))
SERVICE = os.environ.get("NETPRIO_SOCKET", "/run/netprio/socket")
NUMBERS = 96
LIMIT = 156
SLOWED = 64


def button(text, action, kind=""):
    made = QPushButton(text, objectName=kind)
    made.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    made.setCursor(Qt.CursorShape.PointingHandCursor)
    made.clicked.connect(lambda: action())
    return made


def group(buttons):
    frame = QFrame(objectName="group")
    layout = QHBoxLayout(frame)
    layout.setContentsMargins(2, 2, 2, 2)
    layout.setSpacing(2)
    for made in buttons.buttons():
        layout.addWidget(made)
    return frame


def number_label(width):
    label = QLabel(objectName="number")
    label.setFont(sized(label.font(), 14, tabular=True))
    label.setFixedWidth(width)
    label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return label


class Speed(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedWidth(NUMBERS)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(1)
        self.octets = number_label(NUMBERS)
        self.bits = number_label(NUMBERS)
        self.bits.setObjectName("bits")
        self.bits.setFont(sized(self.bits.font(), 12, tabular=True))
        layout.addStretch()
        layout.addWidget(self.octets)
        layout.addWidget(self.bits)
        layout.addStretch()

    def show_rate(self, rate):
        idle = rate < 5000
        self.octets.setText("–" if idle else octets(rate))
        self.bits.setText(bits(rate))
        self.bits.setVisible(not idle)
        if self.octets.property("faint") != idle:
            self.octets.setProperty("faint", idle)
            self.octets.style().polish(self.octets)


class Service(QObject):
    """The connection to the system service that does the actual work."""

    received = Signal(dict)
    connected = Signal(bool)

    def __init__(self):
        super().__init__()
        self.online = False
        self.socket = QLocalSocket(self)
        self.socket.connected.connect(lambda: self._switch(True))
        self.socket.disconnected.connect(lambda: self._switch(False))
        self.socket.readyRead.connect(self._read)
        self.retry = QTimer(self, interval=2000)
        self.retry.timeout.connect(self.connect_to_service)
        self.retry.start()

    def connect_to_service(self):
        if self.socket.state() == QLocalSocket.LocalSocketState.UnconnectedState:
            self.socket.connectToServer(SERVICE)

    def _switch(self, online):
        self.online = online
        self.connected.emit(online)

    def _read(self):
        while self.socket.canReadLine():
            self.received.emit(json.loads(bytes(self.socket.readLine().data())))

    def send(self, **message):
        if self.online:
            self.socket.write(json.dumps(message).encode() + b"\n")


UNITS = (MEBIBYTE, 1e6)


class Popup(QFrame):
    """Two speeds, each in both units, below the button that opened it."""

    def __init__(self, parent, title, values, done, automatic=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.done = done
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card = QFrame(objectName="popup")
        outer.addWidget(card)
        layout = QGridLayout(card)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(10)
        heading = QLabel(title)
        heading.setFont(sized(heading.font(), 14, QFont.Weight.DemiBold))
        layout.addWidget(heading, 0, 0, 1, 5)
        self.automatic = None
        if automatic is not None:
            self.automatic = Switch("Measure automatically")
            self.automatic.setChecked(automatic)
            self.automatic.toggled.connect(self._enable)
            layout.addWidget(self.automatic, 2, 0, 1, 5)
        self.fields = []
        for i, (label, value) in enumerate(zip(("Download", "Upload"), values)):
            layout.addWidget(QLabel(label), 3 + i, 0)
            pair = [self._field(value, unit) for unit in UNITS]
            for j, (field, name) in enumerate(zip(pair, ("MiB/s", "Mbit/s"))):
                layout.addWidget(field, 3 + i, 1 + 2 * j)
                layout.addWidget(QLabel(name, objectName="hint"), 3 + i, 2 + 2 * j)
            pair[0].textEdited.connect(lambda _, pair=pair: self._convert(pair[0], UNITS[0], pair[1], UNITS[1]))
            pair[1].textEdited.connect(lambda _, pair=pair: self._convert(pair[1], UNITS[1], pair[0], UNITS[0]))
            self.fields.append(pair)
        buttons = QHBoxLayout()
        buttons.addStretch()
        if automatic is None and any(values):
            buttons.addWidget(button("Remove", self.clear, "ghost"))
        buttons.addWidget(button("Apply", self.apply, "main"))
        layout.addLayout(buttons, 5, 0, 1, 5)
        self._enable()

    def _field(self, value, unit):
        field = QLineEdit(objectName="number", placeholderText="No limit")
        check = QDoubleValidator(0, 10000, 3, field)
        check.setNotation(QDoubleValidator.Notation.StandardNotation)
        field.setValidator(check)
        field.setText(f"{value / unit:.4g}" if value else "")
        field.setFixedWidth(90)
        field.returnPressed.connect(self.apply)
        return field

    @staticmethod
    def _rate(field, unit):
        text = field.text().replace(",", ".")
        return int(float(text) * unit) if text and text != "." else 0

    def _convert(self, source, unit, target, other):
        rate = self._rate(source, unit)
        target.setText(f"{rate / other:.4g}" if rate else "")

    def _enable(self):
        for field in (field for pair in self.fields for field in pair):
            field.setEnabled(not (self.automatic and self.automatic.isChecked()))

    def open_below(self, anchor):
        self.adjustSize()
        self.move(anchor.mapToGlobal(QPoint(anchor.width() - self.width(), anchor.height() + 6)))
        self.show()
        if self.fields[0][0].isEnabled():
            self.fields[0][0].setFocus()
            self.fields[0][0].selectAll()

    def clear(self):
        for field in (field for pair in self.fields for field in pair):
            field.clear()
        self.apply()

    def apply(self):
        values = [self._rate(pair[0], UNITS[0]) for pair in self.fields]
        self.done([value or None for value in values], bool(self.automatic and self.automatic.isChecked()))
        self.close()


class Row(QFrame):
    clicked = Signal(str)

    def __init__(self, key, window):
        super().__init__(objectName="row")
        self.key = key
        self.window_ = window
        self.app = {}
        self.setFixedHeight(54)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 8, 0)
        layout.setSpacing(12)
        self.icon = QLabel()
        self.icon.setFixedSize(26, 26)
        layout.addWidget(self.icon)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        self.name = QLabel()
        self.name.setFont(sized(self.name.font(), 14, QFont.Weight.Medium))
        self.name.setMinimumWidth(80)
        self.sub = QLabel(objectName="sub")
        texts.addStretch()
        texts.addWidget(self.name)
        texts.addWidget(self.sub)
        texts.addStretch()
        layout.addLayout(texts, 1)
        self.slowed = number_label(SLOWED)
        self.slowed.setObjectName("slowed")
        self.slowed.setFont(sized(self.slowed.font(), 13, tabular=True))
        layout.addWidget(self.slowed)
        self.down = Speed()
        self.up = Speed()
        layout.addWidget(self.down)
        layout.addWidget(self.up)
        layout.addSpacing(12)
        self.priority = Priority()
        self.priority.chosen.connect(self.choose)
        layout.addWidget(self.priority)
        self.limit = button("", self.edit_limit, "limit")
        self.limit.setFixedWidth(LIMIT)
        layout.addWidget(self.limit)
        for widget in (self.priority, self.limit):
            policy = widget.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            widget.setSizePolicy(policy)
        self.block = button("", self.toggle_block, "limit")
        self.block.setFixedWidth(72)
        layout.addWidget(self.block)

    def change(self, **fields):
        self.window_.service.send(cmd="rule", app=self.key, name=self.app["name"], **fields)

    def choose(self, level):
        if level != "low":
            self.change(priority=level)
        elif self.app["priority"] != "low":
            self.change(priority=level, yields=False)
        elif self.window_.line.get("router"):
            self.change(yields=not self.app["yields"])

    def toggle_block(self):
        self.change(blocked=not self.app["blocked"])

    def edit_limit(self):
        popup = Popup(
            self.window_,
            f"Limit {self.name.text()}",
            (self.app["down"], self.app["up"]),
            lambda values, _: self.change(down=values[0], up=values[1]),
        )
        popup.open_below(self.limit)

    def mousePressEvent(self, event):
        self.clicked.emit(self.key)

    def select(self, selected):
        if self.property("selected") != selected:
            self.setProperty("selected", selected)
            self.style().polish(self)

    def show_slowdown(self, slowed, blocked):
        known = self.window_.line["known"]
        self.slowed.setText(
            "\n".join(
                f"{arrow} −{min(part, 0.99):.0%}".replace("%", " %")
                for arrow, part, measured in zip("↓↑", slowed, known)
                if part is not None and measured
            )
        )
        state = "blocked" if blocked else "slowed" if slowed != [None, None] else ""
        if self.property("state") != state:
            self.setProperty("state", state)
            self.style().polish(self)

    def show_app(self, app):
        if not self.app:
            title = self.window_.icons.name(self.key, app["name"])
            self.name.setText(title)
            self.icon.setPixmap(self.window_.icons.pixmap(self.key, title, 26, self.devicePixelRatioF()))
        self.app = app
        self.show_slowdown(app.get("slowed", [None, None]), app["blocked"])
        self.down.show_rate(app["rate"][0])
        self.up.show_rate(app["rate"][1])
        self.priority.show_level(app["priority"], app["effective"], app.get("yields") and self.window_.line.get("router"))
        self.priority.setVisible(not app["blocked"])
        self.limit.setVisible(not app["blocked"])

        if app["blocked"]:
            state = "Blocked"
        elif app["focused"]:
            state = "Focused"
        elif app.get("yielding"):
            state = "Yielding"
        else:
            state = "" if app["running"] else "Not running"
        self.sub.setText(state)
        self.sub.setVisible(bool(state))
        if self.sub.property("blocked") != app["blocked"]:
            self.sub.setProperty("blocked", app["blocked"])
            self.sub.style().polish(self.sub)

        limits = [(arrow, app[way]) for arrow, way in (("↓", "down"), ("↑", "up")) if app[way]]
        lines = [
            "  ".join(f"{arrow} {short(rate / unit)}" for arrow, rate in limits) + f" {name}"
            for unit, name in zip(UNITS, ("MiB/s", "Mbit/s"))
        ]
        self.limit.setText("\n".join(lines) if limits else "No limit")
        if self.limit.property("on") != bool(limits):
            self.limit.setProperty("on", bool(limits))
            self.limit.style().polish(self.limit)
        self.block.setText("Unblock" if app["blocked"] else "Block")


class Traffic(QWidget):
    def __init__(self, title, colors, *buttons):
        super().__init__()
        self.colors = colors
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        top = QHBoxLayout()
        top.setSpacing(12)
        self.title = QLabel(title, objectName="title")
        self.title.setFixedHeight(34)
        top.addWidget(self.title)
        for made in buttons:
            top.addWidget(made)
        top.addStretch()
        layout.addLayout(top)
        speeds = QHBoxLayout()
        speeds.setSpacing(28)
        self.speeds = []
        for _ in range(2):
            label = QLabel()
            label.setFont(sized(label.font(), 18, QFont.Weight.DemiBold, tabular=True))
            label.setTextFormat(Qt.TextFormat.RichText)
            self.speeds.append(label)
            speeds.addWidget(label)
        speeds.addStretch()
        layout.addLayout(speeds)

    def show_rates(self, rates):
        for label, arrow, color, rate in zip(self.speeds, "↓↑", self.colors, rates or (None, None)):
            number, unit = octets(rate).split() if rate is not None else ("–", "")
            beside = f"{unit}&nbsp; {bits(rate)}" if unit else ""
            label.setText(
                f'<span style="color:{color.name()}">{arrow}</span> {number} '
                f'<span style="color:{theme.MUTED}; font-size:13px; font-weight:400">{beside}</span>'
            )


class UsageRow(QFrame):
    def __init__(self, window, app, largest):
        super().__init__(objectName="row")
        self.setFixedHeight(50)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(12)
        title = window.icons.name(app["key"], app["name"])
        icon = QLabel()
        icon.setPixmap(window.icons.pixmap(app["key"], title, 26, window.devicePixelRatioF()))
        layout.addWidget(icon)
        name = QLabel(title)
        name.setFont(sized(name.font(), 14, QFont.Weight.Medium))
        name.setFixedWidth(210)
        layout.addWidget(name)
        share = Share()
        share.show_parts(app["down"] / largest, app["up"] / largest)
        layout.addWidget(share, 1)
        for amount in (app["down"], app["up"], app["down"] + app["up"]):
            label = number_label(NUMBERS)
            label.setText(size(amount))
            layout.addWidget(label)


class Scroll(QScrollArea):
    def __init__(self):
        super().__init__(widgetResizable=True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        content = QWidget()
        self.rows = QVBoxLayout(content)
        self.rows.setContentsMargins(0, 0, 0, 0)
        self.rows.setSpacing(2)
        self.rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(content)
        self.verticalScrollBar().rangeChanged.connect(self.on_range)
        self.on_range(0, 0)

    def on_range(self, _, end):
        bar = self.verticalScrollBar()
        bar.setProperty("idle", not end)
        bar.style().polish(bar)


def header(*columns):
    line = QWidget()
    layout = QHBoxLayout(line)
    layout.setContentsMargins(12, 0, 18, 4)
    layout.setSpacing(12)
    for text, width, align in columns:
        label = QLabel(text, objectName="column")
        if width and align == LEFT:
            label.setIndent(12 if text == "Priority" else 9)
        label.setAlignment(align)
        if width:
            label.setFixedWidth(width)
        layout.addWidget(label, 0 if width else 1)
    return line


LEFT, RIGHT = Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignRight


class Window(QWidget):
    def __init__(self, service):
        super().__init__(objectName="window")
        self.setWindowTitle("Netprio")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMinimumSize(1040, 520)
        self.resize(1080, 780)
        self.service = service
        self.apps = {}
        self.history = {}
        self.total = []
        self.elsewhere = []
        self.line = {}
        self.settings = {}
        self.past = {}
        self.rows = {}
        self.order = []
        self.selected = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 14, 14)
        layout.setSpacing(0)
        layout.addLayout(self._top())
        layout.addSpacing(14)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._live())
        self.pages.addWidget(self._usage())
        self.pages.addWidget(self._offline())
        self.pages.setCurrentIndex(2)
        layout.addWidget(self.pages, 1)
        self.icons = Icons()

        service.received.connect(self.receive)
        service.connected.connect(self.on_connected)
        QShortcut(QKeySequence("Ctrl+F"), self, self.search.setFocus)
        QShortcut(QKeySequence("Escape"), self, self.escape)
        self.usage_timer = QTimer(self, interval=5000)
        self.usage_timer.timeout.connect(self.ask_usage)

    def _top(self):
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 10, 0)
        top.setSpacing(6)
        self.tabs = QButtonGroup(self)
        for i, text in enumerate(("Live", "Usage")):
            tab = button(text, lambda i=i: self.open_page(i), "tab")
            tab.setCheckable(True)
            self.tabs.addButton(tab, i)
        self.tabs.button(0).setChecked(True)
        top.addWidget(group(self.tabs))
        top.addStretch()
        self.focus = Switch("Boost focused window")
        self.focus.clicked.connect(lambda on: self.service.send(cmd="settings", focus=on))
        self.enabled = Switch("Enabled")
        self.enabled.clicked.connect(lambda on: self.service.send(cmd="settings", enabled=on))
        top.addWidget(self.focus)
        top.addSpacing(18)
        top.addWidget(self.enabled)
        return top

    def _live(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.back = button("Show all", lambda: self.select(None), "small")
        self.own = Traffic("All programs", (DOWN, UP), self.back)
        self.others = Traffic("Other devices", (OTHERS_DOWN, OTHERS_UP))
        self.others.hide()
        summary = QHBoxLayout()
        summary.setContentsMargins(0, 0, 10, 0)
        summary.setSpacing(24)
        summary.addWidget(self.own, 1)
        summary.addWidget(self.others, 1)
        layout.addLayout(summary)
        layout.addSpacing(10)
        self.graph = Graph()
        self.graph.setFixedHeight(190)
        graph = QHBoxLayout()
        graph.setContentsMargins(0, 0, 10, 0)
        graph.addWidget(self.graph)
        layout.addLayout(graph)
        layout.addSpacing(6)

        speeds = QHBoxLayout()
        speeds.setContentsMargins(0, 0, 10, 0)
        self.capacity = QLabel(objectName="hint")
        self.edit = button("Change", self.edit_line, "small")
        speeds.addWidget(self.capacity)
        speeds.addWidget(self.edit)
        speeds.addStretch()
        # Its clear button makes Qt look for icons that do not exist, which takes 0.2 s with the theme folders.
        QIcon.setThemeSearchPaths([])
        QIcon.setFallbackSearchPaths([])
        self.search = QLineEdit(objectName="search", placeholderText="Find a program", clearButtonEnabled=True)
        self.search.setFixedWidth(210)
        self.search.textChanged.connect(self.on_search)
        speeds.addWidget(self.search)
        layout.addLayout(speeds)
        layout.addSpacing(16)

        layout.addWidget(
            header(
                ("Program", 0, LEFT),
                ("Slowed", SLOWED, RIGHT),
                ("Download", NUMBERS, RIGHT),
                ("Upload", NUMBERS, RIGHT),
                ("Priority", 284, LEFT),
                ("Limit", LIMIT, LEFT),
                ("", 72, LEFT),
            )
        )
        self.list = Scroll()
        self.empty = QLabel("Nothing found", objectName="hint", alignment=Qt.AlignmentFlag.AlignCenter)
        self.empty.setFixedHeight(80)
        self.empty.hide()
        self.list.rows.addWidget(self.empty)
        layout.addWidget(self.list, 1)
        return page

    def _usage(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        summary = QHBoxLayout()
        summary.setContentsMargins(0, 0, 10, 0)
        self.sum = QLabel(objectName="title")
        summary.addWidget(self.sum)
        summary.addStretch()
        self.periods = QButtonGroup(self)
        for i, (text, period) in enumerate((("Today", "today"), ("This week", "week"), ("This month", "month"))):
            tab = button(text, self.ask_usage, "tab")
            tab.setCheckable(True)
            tab.setProperty("period", period)
            self.periods.addButton(tab, i)
        self.periods.button(0).setChecked(True)
        summary.addWidget(group(self.periods))
        layout.addLayout(summary)
        layout.addSpacing(18)
        layout.addWidget(
            header(
                ("Program", 0, LEFT),
                ("Download", NUMBERS, RIGHT),
                ("Upload", NUMBERS, RIGHT),
                ("Total", NUMBERS, RIGHT),
            )
        )
        self.usage_list = Scroll()
        layout.addWidget(self.usage_list, 1)
        return page

    def _offline(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(6)
        title = QLabel("The netprio service is not running", objectName="title", alignment=Qt.AlignmentFlag.AlignCenter)
        hint = QLabel(
            "Check it with: systemctl status netprio", objectName="hint", alignment=Qt.AlignmentFlag.AlignCenter
        )
        hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(title)
        layout.addWidget(hint)
        return page

    def on_connected(self, online):
        if online:
            self.open_page(self.tabs.checkedId())
        else:
            self.pages.setCurrentIndex(2)
            self.usage_timer.stop()

    def open_page(self, page):
        if not self.service.online:
            return
        self.pages.setCurrentIndex(page)
        if page == 1:
            self.ask_usage()
            self.usage_timer.start()
        else:
            self.usage_timer.stop()

    def ask_usage(self):
        if self.isVisible():
            self.service.send(cmd="usage", period=self.periods.checkedButton().property("period"))

    def escape(self):
        if self.search.text():
            self.search.clear()
        elif self.selected:
            self.select(None)

    def on_search(self):
        if self.search.text() and not self.past:
            self.service.send(cmd="usage", period="month")
        self.refresh(resort=True)

    def edit_line(self):
        rates = self.line["rates"] if self.settings["auto"] else (self.settings["down"], self.settings["up"])

        def done(values, automatic):
            chosen = {} if automatic else {way: value for way, value in zip(("down", "up"), values) if value}
            self.service.send(cmd="settings", auto=automatic, **chosen)

        Popup(
            self,
            "Speed of your line",
            rates,
            done,
            self.settings["auto"],
        ).open_below(self.edit)

    def select(self, key):
        self.selected = None if key == self.selected else key
        self.refresh()

    def receive(self, message):
        kind = message["type"]
        if kind == "history":
            self.total = [tuple(point) for point in message["total"]]
            self.elsewhere = message.get("others", [])
            self.history = {key: [tuple(point) for point in points] for key, points in message["apps"].items()}
        elif kind == "state":
            self.settings, self.apps = message["settings"], {app["key"]: app for app in message["apps"]}
            self.line = message["line"]
            if message["second"]:
                self.total = (self.total + [tuple(self.line["total"])])[-300:]
                self.elsewhere = (self.elsewhere + [self.line.get("others")])[-300:]
                for key, app in self.apps.items():
                    self.history[key] = (self.history.get(key, [(0, 0)] * 300) + [tuple(app["rate"])])[-300:]
                self.history = {key: points for key, points in self.history.items() if key in self.apps}
            self.refresh()
        elif kind == "usage":
            if message["period"] == "month":
                self.past = {app["key"]: app for app in message["apps"]}
            if self.pages.currentIndex() == 1:
                self.show_usage(message)
            else:
                self.refresh(resort=True)

    def showEvent(self, event):
        super().showEvent(event)
        self.setFocus()
        self.refresh(resort=True)

    def refresh(self, resort=False):
        if not self.settings or not self.isVisible():
            return
        self.focus.setChecked(self.settings["focus"])
        self.enabled.setChecked(self.settings["enabled"])

        chosen = self.selected if self.selected in self.apps else None
        points = self.history.get(chosen, []) if chosen else self.total
        rates = self.apps[chosen]["rate"] if chosen else self.line["total"]
        self.own.title.setText(self.icons.name(chosen, self.apps[chosen]["name"]) if chosen else "All programs")
        self.back.setVisible(bool(chosen))
        capacity = self.line["rates"][0] if self.settings["enabled"] and self.line["known"][0] else None
        shared = bool(self.line.get("router")) and "others" in self.line
        self.own.show_rates(rates)
        self.others.show_rates(self.line.get("others"))
        self.others.setVisible(shared)
        self.graph.show_points(points, self.elsewhere if shared else [], capacity if not chosen else None)
        self.capacity.setText(self.describe_line())
        self.edit.setVisible(self.settings["enabled"])
        self.show_rows(resort)

    def describe_line(self):
        if not self.line["device"]:
            return "No internet connection"
        if not self.settings["enabled"]:
            return "Switched off"
        parts = [
            f"{arrow} {octets(rate)} ({bits(rate)})" if known else f"{arrow} not measured yet"
            for arrow, rate, known in zip("↓↑", self.line["rates"], self.line["known"])
        ]
        text = "Line  " + "   ".join(parts)
        return text

    def visible_apps(self):
        words = self.search.text().lower().split()
        if not words:
            ruled = lambda app: app["priority"] != "normal" or app["down"] or app["up"] or app["blocked"]
            return {key: app for key, app in self.apps.items() if app["seen"] or ruled(app) or key == self.selected}
        known = dict(self.apps)
        for key, app in self.past.items():
            if key not in known:
                known[key] = {
                    "key": key, "name": app["name"], "running": False, "focused": False, "rate": [0, 0], "seen": False,
                    "effective": "normal", "priority": "normal", "down": None, "up": None, "blocked": False,
                    "yields": True,
                }  # fmt: skip
        return {
            key: app
            for key, app in known.items()
            if all(word in f"{key} {self.icons.name(key, app['name'])}".lower() for word in words)
        }

    def show_rows(self, resort):
        shown = self.visible_apps()

        def rank(key):
            recent = self.history.get(key, [])[-10:]
            mean = sum(sum(point) for point in recent) / max(1, len(recent))
            return (
                -(len(f"{mean / 50000:.0f}") if mean > 50000 else 0),
                not shown[key]["running"],
                shown[key]["name"].lower(),
            )

        # Rows must not move away under the mouse.
        if resort or shown.keys() != set(self.order) or not self.list.underMouse():
            fixed = self.list.underMouse() and not resort
            order = [key for key in self.order if key in shown] if fixed else sorted(shown, key=rank)
            order += sorted((key for key in shown if key not in set(order)), key=rank)
            if order != self.order:
                self.arrange(order)
        for key in self.order:
            self.rows[key].show_app(shown[key])
            self.rows[key].select(key == self.selected)
        self.empty.setVisible(not self.order)

    def arrange(self, order):
        self.setUpdatesEnabled(False)
        for key in set(self.rows) - set(order):
            row = self.rows.pop(key)
            self.list.rows.removeWidget(row)
            row.hide()
            row.deleteLater()
        for i, key in enumerate(order):
            if key not in self.rows:
                self.rows[key] = Row(key, self)
                self.rows[key].clicked.connect(self.select)
            if self.list.rows.indexOf(self.rows[key]) != i:
                self.list.rows.removeWidget(self.rows[key])
                self.list.rows.insertWidget(i, self.rows[key])
        self.order = order
        self.setUpdatesEnabled(True)

    def show_usage(self, message):
        if message["period"] != self.periods.checkedButton().property("period"):
            return
        rows = self.usage_list.rows
        while rows.count():
            rows.takeAt(0).widget().deleteLater()
        apps = message["apps"]
        down, up = sum(app["down"] for app in apps), sum(app["up"] for app in apps)
        self.sum.setText(f"{size(down)} down, {size(up)} up")
        if not apps:
            rows.addWidget(QLabel("Nothing recorded yet", objectName="hint"))
        largest = max((app["down"] + app["up"] for app in apps), default=1) or 1
        for app in apps[:100]:
            rows.addWidget(UsageRow(self, app, largest))


class Tray(QSystemTrayIcon):
    def __init__(self, window):
        super().__init__(QIcon(f"{HERE}/tray.svg"))
        self.window_ = window
        self.menu = QMenu()
        self.menu.addAction("Open", self.open)
        self.pause = self.menu.addAction("Enabled", self.toggle)
        self.pause.setCheckable(True)
        self.menu.addSeparator()
        self.menu.addAction("Quit", QApplication.quit)
        self.setContextMenu(self.menu)
        self.setToolTip("Netprio")
        self.activated.connect(self.on_click)
        window.service.received.connect(self.receive)

    def receive(self, message):
        if message["type"] == "state":
            self.pause.setChecked(message["settings"]["enabled"])
            down, up = message["line"]["total"]
            # Every change is announced on D-Bus.
            if (text := f"Netprio\n↓ {octets(down)}, {bits(down)}\n↑ {octets(up)}, {bits(up)}") != self.toolTip():
                self.setToolTip(text)

    def toggle(self):
        self.window_.service.send(cmd="settings", enabled=self.pause.isChecked())

    def on_click(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.window_.isVisible() and self.window_.isActiveWindow():
                self.window_.hide()
            else:
                self.open()

    def open(self):
        # Wayland does not let a program bring its window to the front, but a newly shown one gets the focus.
        if not self.window_.isActiveWindow():
            self.window_.hide()
        self.window_.show()


def main():
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = QApplication(sys.argv)
    app.setApplicationName("Netprio")
    app.setDesktopFileName("netprio")
    app.setWindowIcon(QIcon(f"{HERE}/icon.svg"))
    app.setQuitOnLastWindowClosed(False)

    address = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "netprio-window")
    running = QLocalSocket()
    running.connectToServer(address)
    if running.waitForConnected(300):
        if "--tray" not in sys.argv:
            running.write(b"open\n")
            running.waitForBytesWritten(500)
        return 0

    theme.apply(app)
    service = Service()
    window = Window(service)
    tray = Tray(window)
    tray.show()
    service.connect_to_service()

    QLocalServer.removeServer(address)
    server = QLocalServer()
    server.listen(address)

    def on_call():
        call = server.nextPendingConnection()
        call.readyRead.connect(tray.open)
        call.disconnected.connect(call.deleteLater)

    server.newConnection.connect(on_call)
    app.aboutToQuit.connect(lambda: service.socket.blockSignals(True))
    if "--tray" not in sys.argv:
        window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())

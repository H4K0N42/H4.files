from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

import audio
import library
import style
from widgets import AXIS, track_color

SUBTITLE = Qt.ItemDataRole.UserRole


def button(text, action, kind="", tip=""):
    made = QPushButton(text, objectName=kind, toolTip=tip)
    made.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    made.setCursor(Qt.CursorShape.PointingHandCursor)
    made.clicked.connect(lambda: action())
    return made


class FlowLayout(QLayout):
    def __init__(self, parent=None, gap=6):
        super().__init__(parent)
        self.gap = gap
        self.items = []
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self.items.append(item)

    def count(self):
        return len(self.items)

    def itemAt(self, i):
        return self.items[i] if 0 <= i < len(self.items) else None

    def takeAt(self, i):
        return self.items.pop(i) if 0 <= i < len(self.items) else None

    def heightForWidth(self, width):
        return self._place(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._place(rect, True)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self.items:
            size = size.expandedTo(item.minimumSize())
        return size

    def _place(self, rect, move):
        x, y, height = rect.x(), rect.y(), 0
        for item in self.items:
            if item.isEmpty():
                continue
            size = item.sizeHint()
            if x > rect.x() and x + size.width() > rect.right() + 1:
                x, y, height = rect.x(), y + height + self.gap, 0
            if move:
                item.setGeometry(QRect(QPoint(x, y), size))
            x += size.width() + self.gap
            height = max(height, size.height())
        return y + height - rect.y()


class FlowRow(QWidget):
    def __init__(self):
        super().__init__()
        self.flow = FlowLayout(self)

    def event(self, event):
        handled = super().event(event)
        # The chips only know their real size once the stylesheet has reached them.
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest):
            self.setFixedHeight(self.flow.heightForWidth(self.width()))
        return handled


class ClipDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(0, 58)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = option.rect.adjusted(0, 2, 0, -2)
        chosen = option.state & QStyle.StateFlag.State_Selected
        if chosen or option.state & QStyle.StateFlag.State_MouseOver:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(style.RAISED if chosen else style.SURFACE))
            painter.drawRoundedRect(box, 8, 8)
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        font = option.font
        for role, top, color, size in (
            (Qt.ItemDataRole.DisplayRole, 8, style.TEXT, 14),
            (SUBTITLE, 28, style.MUTED, 12),
        ):
            font.setPixelSize(size)
            painter.setFont(font)
            painter.setPen(QColor(color))
            line = QRect(box.x() + 12, box.y() + top, box.width() - 20, 18)
            text = painter.fontMetrics().elidedText(
                index.data(role) or "", Qt.TextElideMode.ElideRight, line.width()
            )
            painter.drawText(line, left, text)
        painter.restore()


class ClipList(QListWidget):
    def __init__(self):
        super().__init__()
        self.setItemDelegate(ClipDelegate(self))
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def insert(self, i):
        self.insertItem(i, QListWidgetItem())
        if self.count() == 1:
            self.setCurrentRow(0)

    def describe(self, i, title, subtitle):
        self.item(i).setText(title)
        self.item(i).setData(SUBTITLE, subtitle)


class TrackButtons(QWidget):
    changed = Signal(set)

    def __init__(self, row_height):
        super().__init__()
        self.setFixedWidth(104)
        self.row_height = row_height
        self.box = QVBoxLayout(self, spacing=4)
        self.box.setContentsMargins(0, 2, 0, AXIS + 2)
        self.buttons = []
        self.names = []
        self.enabled = set()
        self.soloed = None

    def show_tracks(self, session, enabled):
        if self.names != session.names:
            for old in self.buttons:
                old.deleteLater()
            self.names, self.buttons = session.names, []
            for i, name in enumerate(session.names):
                made = QPushButton(name, checkable=True)
                made.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                made.setCursor(Qt.CursorShape.PointingHandCursor)
                made.setFixedHeight(self.row_height - 4)
                made.setStyleSheet(
                    "QPushButton { text-align: left; padding: 0 10px; min-height: 0; border-radius: 6px;"
                    f" background: transparent; border: 1px solid transparent; color: {style.FAINT}; }}"
                    f"QPushButton:hover {{ background: {style.RAISED}; }}"
                    f"QPushButton:checked {{ background: {style.RAISED}; border-color: {style.INPUT};"
                    f" color: {track_color(i).name()}; }}"
                    f'QPushButton[minus="true"] {{ background: #2a1517; border-color: #5c2529; color: {style.ERROR}; }}'
                )
                made.clicked.connect(lambda _, i=i: self._toggle(i))
                self.box.addWidget(made)
                self.buttons.append(made)
        self.enabled = set(enabled)
        for i, made in enumerate(self.buttons):
            silent = session.envelopes[i].max() < 0.003
            minus = i > 0 and -i in enabled
            made.setChecked(i in enabled)
            made.setProperty("minus", minus)
            made.style().unpolish(made)
            made.style().polish(made)
            name = session.names[i]
            if minus:
                made.setText(f"ohne {name}")
                made.setToolTip(f"{name} wird aus „Alles“ herausgerechnet")
            else:
                made.setText(f"{name} (still)" if silent else name)
                made.setToolTip("Auf dieser Spur ist nichts zu hören" if silent else self._hint(i, name))

    def _hint(self, i, name):
        if self.names != audio.TRACK_NAMES or i == 0:
            return "Spur an- oder ausschalten"
        if self._subtracting():
            return f"{name} auch aus „Alles“ herausrechnen"
        if 0 in self.enabled or (self.enabled == {i} and self.soloed == i):
            clicks = "Zweimal" if 0 in self.enabled else "Nochmal"
            return f"{clicks} klicken: „Alles“ ohne {name}"
        return "Spur an- oder ausschalten"

    def _subtracting(self):
        return any(track < 0 for track in self.enabled)

    def _toggle(self, i):
        soloed, self.soloed = self.soloed, None
        if self.names != audio.TRACK_NAMES:
            chosen = self.enabled ^ {i}
        elif i == 0:
            chosen = set() if self.enabled == {0} else {0}
        elif self._subtracting():
            chosen = self.enabled ^ {-i}
        elif 0 in self.enabled:
            # "Alles" already contains the other tracks, so both together would double them.
            chosen, self.soloed = {i}, i
        elif self.enabled == {i} and soloed == i:
            chosen = {0, -i}
        else:
            chosen = self.enabled ^ {i}
        self.changed.emit(chosen)


class FolderInput(QLineEdit):
    cancelled = Signal()

    def __init__(self):
        super().__init__(objectName="chipInput", placeholderText="Neuer Ordner")
        self.setFixedWidth(170)

    def event(self, event):
        if event.type() == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape:
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if not self.text().strip():
            self.cancelled.emit()


class FolderPicker(QWidget):
    changed = Signal()
    failed = Signal(str)

    def __init__(self):
        super().__init__()
        self.box = QVBoxLayout(self, spacing=12)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.levels = []
        self.entry = None
        self.reset()

    def reset(self):
        self.folder = None
        self._close_entry()
        self._trim(0)
        self._add_level(library.ROOT)
        self.changed.emit()

    @property
    def target(self):
        return self.folder or library.INBOX

    def _trim(self, depth):
        for widget in self.levels[depth:]:
            widget.hide()
            widget.deleteLater()
        del self.levels[depth:]
        while self.box.count() > depth:
            self.box.takeAt(depth)

    @property
    def can_nest(self):
        return self.folder is not None and self.levels[-1].folder != self.folder

    def nest(self):
        self._add_level(self.folder, True)
        self.levels[-1].add.click()
        self.changed.emit()

    def _add_level(self, parent, even_empty=False):
        try:
            folders = library.subfolders(parent)
        except OSError:
            return
        if not folders and not even_empty:
            return
        depth = len(self.levels)
        level = FlowRow()
        level.folder, level.empty = parent, not folders
        buttons = []
        for folder in folders:
            chip = QPushButton(objectName="chip", checkable=True, toolTip=folder.name)
            chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setText(folder.name if len(folder.name) <= 28 else folder.name[:27] + "…")
            chip.clicked.connect(
                lambda checked, folder=folder, chip=chip: self._choose(
                    depth, parent, folder if checked else None, chip, buttons
                )
            )
            buttons.append(chip)
            level.flow.addWidget(chip)
        add = button("+ Neu", lambda: self._open_entry(depth, parent, add, field), "chipAdd", "Neuen Ordner anlegen")
        field = FolderInput()
        field.hide()
        field.returnPressed.connect(self.finish)
        field.cancelled.connect(self._close_entry)
        level.add = add
        level.flow.addWidget(add)
        level.flow.addWidget(field)
        self.levels.append(level)
        self.box.addWidget(level)

    def _open_entry(self, depth, parent, add, field):
        self._close_entry()
        self.entry = (depth, parent, add, field)
        add.hide()
        field.show()
        field.setFocus()

    def _close_entry(self):
        if not self.entry:
            return
        depth, _, add, field = self.entry
        self.entry = None
        if field.hasFocus():
            self.setFocus()
        field.clear()
        field.hide()
        add.show()
        if self.levels[depth].empty:
            self._trim(depth)
            self.changed.emit()

    def finish(self):
        """Creates the folder that is being typed, if any; False if that failed."""
        if not self.entry:
            return True
        depth, parent, _, field = self.entry
        if not field.text().strip():
            self._close_entry()
            return True
        try:
            folder = library.new_folder(parent, field.text())
        except (OSError, ValueError) as error:
            self.failed.emit(str(error))
            return False
        self._close_entry()
        self._trim(depth)
        self._add_level(parent)
        next(chip for chip in self.levels[depth].findChildren(QPushButton) if chip.toolTip() == folder.name).click()
        return True

    def _choose(self, depth, parent, folder, chosen, buttons):
        self._close_entry()
        for chip in buttons:
            chip.setChecked(folder is not None and chip is chosen)
        self._trim(depth + 1)
        self.folder = folder or (parent if depth else None)
        if folder:
            self._add_level(folder)
        self.changed.emit()


class Card(QFrame):
    clicked = Signal()

    def __init__(self, title, tip):
        super().__init__(objectName="passage", toolTip=tip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.box = QVBoxLayout(self, spacing=2)
        self.box.setContentsMargins(14, 10, 8, 6)
        self.box.addWidget(QLabel(title, wordWrap=True, textFormat=Qt.TextFormat.PlainText))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()


class PassageCard(Card):
    def __init__(self, title, details, remove):
        super().__init__(title, "Anklicken: anhören und anpassen")
        row = QHBoxLayout()
        row.addWidget(QLabel(details, objectName="hint"), 1)
        self.listen_button = button("Anhören", self.clicked.emit, "small")
        self.remove_button = button("Entfernen", remove, "small")
        row.addWidget(self.listen_button)
        row.addWidget(self.remove_button)
        self.box.addLayout(row)

    def set_active(self, active):
        self.setProperty("active", active)
        self.style().unpolish(self)
        self.style().polish(self)


class MatchCard(Card):
    def __init__(self, ratio, path):
        super().__init__(path.stem, "Anklicken: diesen Clip anhören")
        self.box.setContentsMargins(14, 10, 14, 10)
        folder = " / ".join(path.parent.relative_to(library.ROOT).parts) or "Soundboard"
        details = QLabel(f"{ratio:.0%} · {folder}".replace("%", " %"), objectName="hint", wordWrap=True)
        details.setTextFormat(Qt.TextFormat.PlainText)
        self.box.addWidget(details)


class Toast(QFrame):
    expired = Signal()

    def __init__(self, parent):
        super().__init__(parent, objectName="toast")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(self, spacing=18)
        row.setContentsMargins(20, 14, 14, 14)
        self.text = QLabel()
        self.undo_button = button("Rückgängig", self._undo, tip="Strg+Z")
        row.addWidget(self.text)
        row.addWidget(self.undo_button)
        self.action = None
        self.timer = QTimer(self, singleShot=True, interval=5000)
        self.timer.timeout.connect(self._expire)
        self.hide()

    def offer(self, text, action):
        self.text.setText(text)
        self.action = action
        self.show()
        self.place()
        self.raise_()
        self.timer.start()

    def place(self):
        self.adjustSize()
        self.move((self.parent().width() - self.width()) // 2, self.parent().height() - self.height() - 40)

    def _undo(self):
        self.timer.stop()
        self.hide()
        self.action()

    def _expire(self):
        self.hide()
        self.expired.emit()

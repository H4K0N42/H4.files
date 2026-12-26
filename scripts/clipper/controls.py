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
    QSizePolicy,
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
ROW_HEIGHT = 58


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
        return QSize(0, ROW_HEIGHT)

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

    @property
    def rows(self):
        return max(1, self.viewport().height() // ROW_HEIGHT)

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

    def show_tracks(self, session, enabled):
        if self.names != session.names:
            for old in self.buttons:
                old.deleteLater()
            self.names, self.buttons = session.names, []
            self.setFixedHeight(self.row_height * len(session.names) + AXIS)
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
            silent = session.envelopes[i].max() < audio.SILENCE
            minus = i > 0 and -i in enabled
            made.setChecked(i in enabled)
            made.setProperty("minus", minus)
            made.style().unpolish(made)
            made.style().polish(made)
            name = session.names[i]
            if minus:
                made.setText(f"no {name}")
                made.setToolTip(f"{name} is being removed from “All”. Click again to bring it back")
            else:
                made.setText(name)
                made.setToolTip("There is nothing to hear on this track" if silent else self._hint(i, name))

    def _hint(self, i, name):
        if self.names != audio.TRACK_NAMES or i == 0:
            return "Turn this track on or off"
        if self._subtracting():
            return f"Remove {name} from “All” as well"
        if 0 in self.enabled:
            return f"Remove {name} from “All”. To hear only {name}, turn off “All” first"
        return "Turn this track on or off"

    def _subtracting(self):
        return any(track < 0 for track in self.enabled)

    def _toggle(self, i):
        if self.names != audio.TRACK_NAMES:
            chosen = self.enabled ^ {i}
        elif i == 0:
            chosen = set() if self.enabled == {0} else {0}
        elif 0 in self.enabled:
            # "All" already contains the other tracks, so they can only be taken out of it.
            chosen = self.enabled ^ {-i}
        else:
            chosen = self.enabled ^ {i}
        self.changed.emit(chosen)


class FolderInput(QLineEdit):
    cancelled = Signal()

    def __init__(self):
        super().__init__(objectName="chipInput", placeholderText="New folder")
        self.setFixedWidth(170)

    def event(self, event):
        if event.type() == QEvent.Type.ShortcutOverride and event.key() in (
            Qt.Key.Key_Escape,
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
        ):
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

    def select(self, folder):
        self.reset()
        for depth, name in enumerate(folder.relative_to(library.ROOT).parts):
            chips = self.levels[depth].findChildren(QPushButton) if depth < len(self.levels) else []
            chip = next((chip for chip in chips if chip.isCheckable() and chip.toolTip() == name), None)
            if not chip:
                return
            chip.click()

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
        add = button("+ New", lambda: self._open_entry(depth, parent, add, field), "chipAdd", "Create a new folder")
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


class RecentFolders(QWidget):
    chosen = Signal(object)

    def __init__(self):
        super().__init__()
        self.box = QVBoxLayout(self, spacing=6)
        self.box.setContentsMargins(0, 0, 0, 0)
        self.box.addWidget(QLabel("Recently used", objectName="section"))
        self.row = None

    def refresh(self):
        if self.row:
            self.row.hide()
            self.row.deleteLater()
        folders = library.recent_folders(6)
        self.setVisible(bool(folders))
        self.row = FlowRow()
        for folder in folders:
            tip = " / ".join(folder.relative_to(library.ROOT).parts)
            name = folder.name if len(folder.name) <= 28 else folder.name[:27] + "…"
            self.row.flow.addWidget(button(name, lambda folder=folder: self.chosen.emit(folder), "chip", tip))
        self.box.addWidget(self.row)


class ElidedLabel(QLabel):
    def __init__(self, text="", **options):
        super().__init__(text, **options)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def paintEvent(self, _):
        painter = QPainter(self)
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)


def folder_name(path):
    return " / ".join(path.parent.relative_to(library.ROOT).parts) or "Soundboard"


class FoundClips(QWidget):
    clicked = Signal(object)

    def __init__(self, rows):
        super().__init__()
        box = QVBoxLayout(self, spacing=2)
        box.setContentsMargins(0, 0, 0, 0)
        self.heading = QLabel("You already have", objectName="section")
        box.addWidget(self.heading)
        self.paths = []
        self.rows = []
        for i in range(rows):
            made = button("", lambda i=i: self.clicked.emit(self.paths[i]), "small", "Click to listen")
            folder = QLabel(objectName="hint", textFormat=Qt.TextFormat.PlainText)
            row = QHBoxLayout(spacing=10)
            row.addWidget(made)
            row.addWidget(folder)
            row.addStretch()
            box.addLayout(row)
            self.rows.append((made, folder))
        self.show_paths([])

    def show_paths(self, paths, same=()):
        self.paths = paths
        self.heading.setVisible(bool(paths))
        for i, (made, folder) in enumerate(self.rows):
            made.setVisible(i < len(paths))
            folder.setVisible(i < len(paths))
            if i < len(paths):
                name = paths[i].stem
                made.setText(name if len(name) <= 44 else name[:43] + "…")
                folder.setText(folder_name(paths[i]) + ("  ·  same sound" if paths[i] in same else ""))


class SelectionBar(QFrame):
    """Always there, so that the text below stays in place when something gets selected."""

    listened = Signal()
    removed = Signal()
    match_clicked = Signal(object)

    def __init__(self):
        super().__init__(objectName="card")
        self.setFixedHeight(62)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.title = ElidedLabel(textFormat=Qt.TextFormat.PlainText)
        self.title.setMinimumWidth(200)
        self.length = QLabel(objectName="hint")
        self.listen_button = button("Listen", self.listened.emit, "small")
        self.remove_button = button("Remove", self.removed.emit, "small")
        self.match_label = QLabel("You may already have", objectName="hint")
        self.match_box = QHBoxLayout(spacing=6)
        row = QHBoxLayout(self, spacing=10)
        row.setContentsMargins(20, 8, 10, 8)
        row.addWidget(self.title, 1)
        row.addWidget(self.length)
        row.addWidget(self.listen_button)
        row.addWidget(self.remove_button)
        row.addSpacing(10)
        row.addWidget(self.match_label)
        row.addLayout(self.match_box)
        self.show_passage(None)

    def show_passage(self, title, length=""):
        chosen = title is not None
        self.title.setText((title or "No text") if chosen else "Select the words you want as a clip in the text.")
        self.title.setToolTip(title or "")
        self.length.setText(length)
        for widget in (self.length, self.listen_button, self.remove_button):
            widget.setVisible(chosen)
        self.show_matches([])

    def show_matches(self, matches):
        while item := self.match_box.takeAt(0):
            item.widget().hide()
            item.widget().deleteLater()
        self.match_label.setVisible(bool(matches))
        for ratio, path in matches:
            name = path.stem if len(path.stem) <= 26 else path.stem[:25] + "…"
            likeness = "same sound" if ratio is None else f"{ratio:.0%}"
            tip = f"{path.stem}\n{folder_name(path)}\nClick to listen"
            self.match_box.addWidget(
                button(f"{name}  {likeness}", lambda path=path: self.match_clicked.emit(path), "chip", tip)
            )
        self._fit()

    def _fit(self):
        """Leaves out the least similar matches when the window is too narrow for all."""
        chips = [self.match_box.itemAt(i).widget() for i in range(self.match_box.count())]
        for chip in chips:
            chip.show()
        self.match_label.setVisible(bool(chips))
        while chips and self.layout().totalMinimumSize().width() > self.width():
            chips.pop().hide()
            self.match_label.setVisible(bool(chips))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


class SuggestionBar(QFrame):
    """Always there as well, since suggestions arrive while the text is being read."""

    chosen = Signal(int)
    retried = Signal()
    load_wanted = Signal()

    def __init__(self):
        super().__init__(objectName="card")
        self.setFixedHeight(50)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.label = ElidedLabel(objectName="hint", textFormat=Qt.TextFormat.PlainText)
        self.retry_button = button("Try again", self.retried.emit, "small")
        tip = "Loads the local model that suggests passages. It stays loaded until you close Clipper."
        self.load_button = button("Load model", self.load_wanted.emit, "suggestion", tip)
        self.chips = QHBoxLayout(spacing=6)
        row = QHBoxLayout(self, spacing=10)
        row.setContentsMargins(20, 6, 10, 6)
        row.addLayout(self.chips)
        row.addWidget(self.load_button)
        row.addWidget(self.label, 1)
        row.addWidget(self.retry_button)
        self.show_suggestions(None)

    def show_suggestions(self, suggestions, error=""):
        """None means that they are still on their way."""
        while item := self.chips.takeAt(0):
            item.widget().hide()
            item.widget().deleteLater()
        for i, suggestion in enumerate(suggestions or []):
            title = suggestion.title if len(suggestion.title) <= 34 else suggestion.title[:33] + "…"
            tip = f"{suggestion.title}\n{suggestion.reason}\nKey {i + 1}"
            self.chips.addWidget(button(title, lambda i=i: self.chosen.emit(i), "suggestion", tip))
        self.retry_button.setVisible(bool(error))
        self.load_button.hide()
        if error:
            self.label.setText(f"No suggestions: {error}")
        elif suggestions:
            self.label.setText("")
        else:
            self.label.setText("Looking for good passages …" if suggestions is None else "Nothing stood out here")
        self.label.setToolTip(error)
        self._fit()

    def show_model(self, loading, error):
        self.load_button.setVisible(not loading)
        self.retry_button.hide()
        text = f"The model did not load: {error}" if error else "to get suggestions for this session"
        self.label.setText("Loading the model …" if loading else text)
        self.label.setToolTip(error)
        self._fit()

    def _fit(self):
        chips = [self.chips.itemAt(i).widget() for i in range(self.chips.count())]
        for chip in chips:
            chip.show()
        while chips and self.layout().totalMinimumSize().width() > self.width():
            chips.pop().hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


class Toast(QFrame):
    def __init__(self, parent):
        super().__init__(parent, objectName="toast")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(self, spacing=18)
        row.setContentsMargins(20, 14, 14, 14)
        self.text = QLabel()
        self.undo_button = button("Undo", self._undo, tip="Ctrl+Z")
        row.addWidget(self.text)
        row.addWidget(self.undo_button)
        self.action = None
        self.timer = QTimer(self, singleShot=True, interval=5000)
        self.timer.timeout.connect(self.hide)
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

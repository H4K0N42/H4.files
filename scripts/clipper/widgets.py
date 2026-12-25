import bisect
import math
from datetime import datetime

import numpy as np
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QTextEdit, QWidget

import style
from audio import ENV_RATE, heard

TRACK_COLORS = [QColor(c) for c in ("#c8c8cc", "#4ade9c", "#7d9bff", "#fbbf5c")]
ACCENT = QColor(style.PRIMARY)
CLIP_POINT = QColor(style.ERROR)
CUT = QColor(239, 68, 68, 110)
UNUSED = QColor("#44454c")
SUBTRACTED = QColor("#8f4a4a")
LIFT = QColor(255, 255, 255, 40)
FADE = QColor(0, 0, 0, 130)
FADE_LINE = QColor("#fbbf5c")
AXIS = 26
PAUSE = 0.7
CLOSE_PIXELS = 40
MIN_LENGTH = 0.05
MAX_LINE_WORDS = 40


def track_color(track):
    return TRACK_COLORS[track % len(TRACK_COLORS)]


def clock(session, seconds):
    return datetime.fromtimestamp(session.start + seconds).strftime("%H:%M:%S")


def fade_gain(fade, moment):
    silent, full = fade
    return min(max((moment - silent) / (full - silent), 0), 1)


class Timeline(QWidget):
    seek = Signal(float)
    selected = Signal(float, float)
    adjusted = Signal(float, float)
    cut = Signal(float, float)
    restored = Signal(object)

    def __init__(self, editing=False, row_height=44):
        super().__init__()
        self.editing = editing
        self.row_height = row_height
        self.session = None
        self.view = (0.0, 1.0)
        self.limits = (0.0, 1.0)
        self.range = None
        self.adjustable = editing
        self.playhead = None
        self.fades = []
        self.faded = None
        self.drag = None
        self.passage = None
        self.cuts = []
        self.cutting = None
        self.lifting = []
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setMouseTracking(True)

    def show_session(self, session, view, limits=None):
        self.session = session
        self.limits = limits or (0.0, session.duration)
        self.setFixedHeight(self.row_height * len(session.tracks) + AXIS)
        self.set_view(*view)

    def set_view(self, start, end):
        low, high = self.limits
        length = min(max(end - start, 0.5), high - low)
        start = min(max(start, low), high - length)
        self.view = (start, start + length)
        self.update()

    def x(self, seconds):
        start, end = self.view
        return (seconds - start) / (end - start) * self.width()

    def time(self, x):
        start, end = self.view
        return min(max(start + x / max(1, self.width()) * (end - start), self.limits[0]), self.limits[1])

    def wheelEvent(self, event):
        start, end = self.view
        delta = event.angleDelta()
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier or delta.x():
            shift = -(delta.x() or delta.y()) / 120 * (end - start) * 0.15
            self.set_view(start + shift, end + shift)
        else:
            center = self.time(event.position().x())
            zoom = 0.8 ** (delta.y() / 120)
            self.set_view(center - (center - start) * zoom, center + (end - center) * zoom)
        event.accept()

    def _edge(self, x):
        if not self.adjustable or not self.range:
            return None
        distance, edge = min((abs(self.x(value) - x), i) for i, value in enumerate(self.range))
        return edge if distance < 9 else None

    def _shown_cuts(self):
        if self.editing:
            return self.cuts
        return [cut for passage in self.session.passages for cut in passage.cuts]

    def _cuts_in_reach(self):
        return self.passage.cuts if self.passage else self._shown_cuts()

    def _lifted(self, start, end):
        """The cuts a drag takes back; one that only overlaps the rim of a cut makes it longer instead."""
        lifted = []
        for first, last in self._cuts_in_reach():
            overlap = self.x(min(end, last)) - self.x(max(start, first))
            if overlap <= 0:
                continue
            outside = self.x(end) - self.x(start) - overlap
            covered = overlap / (self.x(last) - self.x(first))
            if covered >= 0.8 or overlap > CLOSE_PIXELS or outside <= 5:
                lifted.append((first, last))
        return lifted

    def mousePressEvent(self, event):
        if self.drag or not self.session:
            return
        x = event.position().x()
        if event.button() == Qt.MouseButton.RightButton:
            self.drag = ("cut", x)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        edge = self._edge(x)
        self.before = self.range
        self.pressed = x
        self.drag = ("edge", edge) if edge is not None else ("new", x)

    def mouseMoveEvent(self, event):
        x = event.position().x()
        if not self.drag:
            near = self._edge(x) is not None
            self.setCursor(Qt.CursorShape.SizeHorCursor if near else Qt.CursorShape.ArrowCursor)
            return
        kind, origin = self.drag
        if kind == "cut":
            self.cutting = tuple(sorted((self.time(origin), self.time(x))))
            self.lifting = self._lifted(*self.cutting)
        elif abs(x - self.pressed) <= 5:
            self.range = self.before
        elif kind == "edge":
            other = self.before[1 - origin]
            now = min(self.time(x), other - MIN_LENGTH) if origin == 0 else max(self.time(x), other + MIN_LENGTH)
            self.range = (now, other) if origin == 0 else (other, now)
        elif not self.editing:
            self.range = tuple(sorted((self.time(origin), self.time(x))))
        self.update()

    def mouseReleaseEvent(self, event):
        if not self.drag:
            return
        kind, origin = self.drag
        if (event.button() == Qt.MouseButton.RightButton) != (kind == "cut"):
            return
        self.drag = None
        if kind == "cut":
            chosen, self.cutting = self.cutting, None
            lifted, self.lifting = self.lifting, []
            if not chosen or abs(event.position().x() - origin) <= 5:
                moment = self.time(origin)
                lifted = [(a, b) for a, b in self._cuts_in_reach() if a <= moment <= b]
                chosen = None
            if lifted:
                self.restored.emit(lifted)
            elif chosen:
                self.cut.emit(*chosen)
        elif abs(event.position().x() - self.pressed) <= 5 or (kind == "new" and self.editing):
            self.range = self.before
            self._click(self.pressed)
        elif self.range[1] - self.range[0] < MIN_LENGTH:
            self.range = self.before
        elif kind == "edge":
            self.adjusted.emit(*self.range)
        else:
            chosen, self.range = self.range, None
            self.selected.emit(*chosen)
        self.update()

    def _click(self, x):
        if self.adjustable and self.range and 0 <= self.x(self.range[0]) - x <= CLOSE_PIXELS:
            self.seek.emit(self.range[0])
        elif self._edge(x) == 1:
            self.seek.emit(max(self.range[0], self.range[1] - 1))
        else:
            self.seek.emit(self.time(x))

    def paintEvent(self, _):
        painter = QPainter(self)
        rounded = QPainterPath()
        rounded.addRoundedRect(self.rect(), 8, 8)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setClipPath(rounded)
        painter.fillRect(self.rect(), QColor(style.CANVAS))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        if not self.session:
            return
        start, end = self.view
        width, bottom = self.width(), self.row_height * len(self.session.tracks)

        def shade(first, last, color):
            painter.fillRect(QRectF(self.x(first), 0, max(2, self.x(last) - self.x(first)), bottom), color)

        fill = QColor(ACCENT)
        fill.setAlpha(75)
        if not self.editing:
            for passage in self.session.passages:
                shade(passage.start, passage.end, fill)
        if self.range:
            shade(*self.range, fill)

        cuts = [cut for cut in self._shown_cuts() if cut not in self.lifting]
        if self.lifting:
            shade(*self.cutting, LIFT)
        elif self.cutting:
            cuts.append(self.cutting)
        for first, last in cuts:
            shade(first, last, QColor(style.CANVAS))
            shade(first, last, CUT)

        edges = np.linspace(start * ENV_RATE, end * ENV_RATE, width + 1).astype(int)
        for track, env in enumerate(self.session.envelopes):
            enabled = self.session_enabled()
            painter.setPen(track_color(track) if track in enabled else SUBTRACTED if -track in enabled else UNUSED)
            faded = self.fades if track in enabled and self.range == self.faded else []
            middle = self.row_height * (track + 0.5)
            for x in range(width):
                values = env[edges[x] : max(edges[x + 1], edges[x] + 1)]
                if len(values):
                    moment = start + x / width * (end - start)
                    inside = faded and self.range[0] <= moment <= self.range[1]
                    gain = min(fade_gain(fade, moment) for fade in faded) if inside else 1
                    height = max(0.5, math.sqrt(float(values.max()) * gain) * self.row_height * 0.46)
                    painter.drawLine(QPointF(x, middle - height), QPointF(x, middle + height))

        if self.range == self.faded:
            self._paint_fades(painter)

        painter.setPen(QPen(CLIP_POINT, 2))
        for _, moment in self.session.clips:
            painter.drawLine(QPointF(self.x(moment) - 1, 0), QPointF(self.x(moment) - 1, bottom))
        if self.range and self.adjustable:
            painter.setPen(QPen(ACCENT, 3))
            for value in self.range:
                painter.drawLine(QPointF(self.x(value), 0), QPointF(self.x(value), bottom))
        if self.playhead is not None:
            painter.setPen(QPen(QColor("#ffffff"), 1))
            painter.drawLine(QPointF(self.x(self.playhead), 0), QPointF(self.x(self.playhead), bottom))

        painter.setPen(QColor(style.FAINT))
        steps = (1, 2, 5, 10, 15, 30, 60, 120, 300)
        step = next((s for s in steps if s / (end - start) * width >= 90), 600)
        tick = math.ceil(start / step) * step
        while tick < end:
            painter.drawText(QPointF(self.x(tick) + 2, bottom + 17), clock(self.session, tick))
            tick += step

    def _paint_fades(self, painter):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for track in heard(self.session_enabled()):
            top = self.row_height * track
            half = self.row_height / 2
            for silent, full in self.fades:
                left, right = self.x(silent), self.x(full)
                steps = [i / 24 for i in range(25)]
                for side in (-1, 1):
                    curve = [
                        QPointF(left + (right - left) * step, top + half + side * math.sqrt(step) * half * 0.92)
                        for step in steps
                    ]
                    outer = top + half + side * half
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(FADE)
                    painter.drawPolygon(QPolygonF([QPointF(left, outer), *curve, QPointF(right, outer)]))
                    painter.setPen(QPen(FADE_LINE, 1.5))
                    painter.drawPolyline(QPolygonF(curve))
        painter.restore()

    enabled = None

    def session_enabled(self):
        return self.session.enabled if self.enabled is None else self.enabled


def to_lines(session, tracks):
    lines = []
    marks = [moment for _, moment in session.clips]
    for track in sorted(tracks):
        line = []
        for word in session.words.get(track, []):
            if line:
                crosses = bisect.bisect_right(marks, line[-1][1]) != bisect.bisect_right(marks, word[1])
                if crosses or word[1] - line[-1][2] > PAUSE or len(line) >= MAX_LINE_WORDS:
                    lines.append((line[0][1], track, line))
                    line = []
            line.append(word)
        if line:
            lines.append((line[0][1], track, line))
    return sorted(lines, key=lambda line: line[0])


class Transcript(QTextEdit):
    picked = Signal(list)
    seek = Signal(float)

    def __init__(self):
        super().__init__(readOnly=True, undoRedoEnabled=False)
        self.words = []
        self.starts = []
        self.spoken = []
        self.current = None
        self.pressed = None
        self.passages = []
        self.session = None
        self.top = None
        self.scrolled = False
        self.viewport().setCursor(Qt.CursorShape.IBeamCursor)

    def show_session(self, session):
        bar = self.verticalScrollBar()
        if session is not self.session:
            self.session, self.top, self.scrolled = session, None, False
        elif self.scrolled and self.words:
            self.top = None
        if self.scrolled and self.words and bar.value() < bar.maximum() - 4:
            index = bisect.bisect_left(self.starts, self.cursorForPosition(QPoint(0, 4)).position())
            self.top = self.words[min(index, len(self.words) - 1)][2][1]
        self.words, self.starts, self.current = [], [], None
        self.passages = session.passages
        self.clear()
        cursor = QTextCursor(self.document())
        marks = list(session.clips)
        spaced = QTextBlockFormat()
        spaced.setLineHeight(150, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        cursor.setBlockFormat(spaced)

        def write(text, color, bold=False):
            style = QTextCharFormat()
            style.setForeground(color)
            style.setFontWeight(700 if bold else 400)
            cursor.insertText(text, style)

        def write_marks(until):
            while marks and marks[0][1] <= until:
                write(f"Geclippt um {clock(session, marks.pop(0)[1])}\n", CLIP_POINT, True)

        for start, track, line in to_lines(session, session.enabled):
            write_marks(start)
            write(f"{clock(session, start)}  ", QColor(style.FAINT))
            if len(heard(session.enabled)) > 1:
                write(f"{session.names[track]}  ", track_color(track), True)
            for word in line:
                self.starts.append(cursor.position())
                write(word[0], QColor(style.TEXT))
                self.words.append((self.starts[-1], cursor.position(), word))
                write(" ", QColor(style.TEXT))
            write("\n", QColor(style.TEXT))
        write_marks(math.inf)
        self.spoken = sorted((word[1], i) for i, (_, _, word) in enumerate(self.words))
        self.highlight()
        self.scrolled = False
        QTimer.singleShot(0, self._restore_scroll)

    def _restore_scroll(self):
        bar, moment = self.verticalScrollBar(), self.top
        bar.setValue(bar.maximum())
        self.scrolled = True
        if moment is None:
            return
        for start, _, word in self.words:
            if word[1] >= moment - 0.01:
                cursor = QTextCursor(self.document())
                cursor.setPosition(start)
                bar.setValue(bar.value() + self.cursorRect(cursor).top() - 4)
                return

    def highlight(self):
        extra = []

        def mark(index, color):
            selection = QTextEdit.ExtraSelection()
            selection.cursor = QTextCursor(self.document())
            selection.cursor.setPosition(self.words[index][0])
            selection.cursor.setPosition(self.words[index][1], QTextCursor.MoveMode.KeepAnchor)
            selection.format.setBackground(color)
            extra.append(selection)

        for i, (_, _, (_, start, end)) in enumerate(self.words):
            middle = (start + end) / 2
            using = [p for p in self.passages if p.start < middle < p.end]
            used = len(using)
            if used and all(any(a < middle < b for a, b in p.cuts) for p in using):
                mark(i, CUT)
            elif used:
                color = QColor(ACCENT)
                color.setAlpha(min(120 + 60 * (used - 1), 240))
                mark(i, color)
        if self.current is not None:
            mark(self.current, QColor("#ffffff"))
            extra[-1].format.setForeground(QColor("#000000"))
        self.setExtraSelections(extra)

    def follow(self, moment):
        found = bisect.bisect_right(self.spoken, (moment, math.inf)) - 1 if moment is not None else -1
        index = self.spoken[found][1] if found >= 0 else None
        if index == self.current:
            return
        was_visible = self.current is None or self._visible(self.current)
        self.current = index
        self.highlight()
        # Leaves the text alone after the user scrolled elsewhere or while they are selecting.
        if index is not None and was_visible and self.pressed is None and not self._visible(index):
            bar = self.verticalScrollBar()
            bar.setValue(bar.value() + self._word_rect(index).top() - self.viewport().height() // 3)

    def _word_rect(self, index):
        cursor = QTextCursor(self.document())
        cursor.setPosition(self.words[index][0])
        return self.cursorRect(cursor)

    def _visible(self, index):
        return self.viewport().rect().contains(self._word_rect(index).center())

    def resizeEvent(self, event):
        bar = self.verticalScrollBar()
        at_end = bar.value() == bar.maximum()
        super().resizeEvent(event)
        if at_end:
            bar.setValue(bar.maximum())

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.pressed = event.position()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        self.mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if event.button() != Qt.MouseButton.LeftButton or self.pressed is None:
            return
        moved = (event.position() - self.pressed).manhattanLength() > 5
        self.pressed = None
        cursor = self.textCursor()
        first, last = cursor.selectionStart(), cursor.selectionEnd()
        cursor.clearSelection()
        self.setTextCursor(cursor)
        if moved:
            chosen = [word for start, end, word in self.words if start < last and end > first]
            if chosen:
                self.picked.emit(chosen)
        elif self.words:
            position = self.cursorForPosition(event.position().toPoint()).position()
            index = max(0, bisect.bisect_right(self.starts, position) - 1)
            self.seek.emit(self.words[index][2][1])

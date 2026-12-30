import bisect
import math
from datetime import datetime

import numpy as np
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextOption
from PySide6.QtWidgets import QMenu, QScrollBar, QTextEdit, QWidget

import spelling
import style
from audio import ENV_RATE, TRACK_NAMES, audible, heard, spans, without

TRACK_COLORS = [QColor(c) for c in ("#c8c8cc", "#4ade9c", "#7d9bff", "#fbbf5c")]
ACCENT = QColor(style.PRIMARY)
CLIP_POINT = QColor(style.ERROR)
SUGGESTED = QColor(style.SUGGESTED)
SUGGESTED_TEXT = QColor(192, 132, 252, 60)
CUT = QColor(239, 68, 68, 110)
UNUSED = QColor("#44454c")
SUBTRACTED = QColor("#8f4a4a")
MUTED_VOICE = QColor("#6e5a35")
LIFT = QColor(255, 255, 255, 40)
FADE = QColor(0, 0, 0, 130)
FADE_LINE = QColor("#fbbf5c")
AXIS = 26
PAUSE = 0.7
CLOSE_PIXELS = 40
BEFORE_START_PIXELS = 120
EDGE_PIXELS = 12
EDGE_ZOOM = 0.08
SLIVER = 0.04
MIN_LENGTH = 0.05
CLICK_PIXELS = 5
DRAG_PIXELS = 15
MAX_LINE_WORDS = 40


def track_color(track):
    return TRACK_COLORS[track % len(TRACK_COLORS)]


def clock(session, seconds):
    return datetime.fromtimestamp(session.start + seconds).strftime("%H:%M:%S")


class TimelineScroll(QScrollBar):
    def __init__(self, timeline):
        super().__init__(Qt.Orientation.Horizontal)
        self.timeline = timeline
        timeline.viewed.connect(self._follow)
        self.valueChanged.connect(self._scroll)

    def _follow(self):
        (low, high), (start, end) = self.timeline.limits, self.timeline.view
        self.blockSignals(True)
        self.setPageStep(round((end - start) * 1000))
        self.setSingleStep(self.pageStep() // 10)
        self.setRange(0, round((high - low - end + start) * 1000))
        self.setValue(round((start - low) * 1000))
        self.blockSignals(False)
        self.update()

    def _scroll(self, value):
        start, end = self.timeline.view
        begin = self.timeline.limits[0] + value / 1000
        self.timeline.set_view(begin, begin + end - start)


class Timeline(QWidget):
    seek = Signal(float)
    selected = Signal(float, float)
    adjusted = Signal(float, float)
    cut = Signal(float, float)
    restored = Signal(object)
    recut = Signal(object, object)
    painted = Signal(int, object, bool)
    viewed = Signal()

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
        self.moved_rim = None
        self.painting = None
        self.unmuting = []
        self.picture = None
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
        self.viewed.emit()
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
            center = self._zoom_center(event.position().x() / max(1, self.width()))
            zoom = 0.8 ** (delta.y() / 120)
            self.set_view(center - (center - start) * zoom, center + (end - center) * zoom)
        event.accept()

    def _zoom_center(self, share):
        start, end = self.view
        if share > 1 - EDGE_ZOOM and end >= self.limits[1] - 0.001:
            return end
        if share < EDGE_ZOOM and start <= self.limits[0] + 0.001:
            return start
        return start + share * (end - start)

    def _edge(self, x):
        if not self.adjustable or not self.range:
            return None
        distance, edge = min((abs(self.x(value) - x), i) for i, value in enumerate(self.range))
        return edge if distance < EDGE_PIXELS else None

    def _shown_cuts(self):
        if self.editing:
            return self.cuts
        return [cut for passage in self.session.passages for cut in passage.cuts]

    def _cuts_in_reach(self):
        return self.passage.cuts if self.passage else self._shown_cuts()

    def _rim(self, x):
        rims = [(abs(self.x(cut[side]) - x), cut, side) for cut in self._cuts_in_reach() for side in (0, 1)]
        distance, cut, side = min(rims, default=(EDGE_PIXELS, None, None))
        return (cut, side) if distance < EDGE_PIXELS else None

    def _muted(self, track):
        combined = self.session.names is TRACK_NAMES
        muted = []
        for start, end, enabled in self._spans(*self.range):
            if audible(enabled, track, combined):
                continue
            if muted and muted[-1][1] == start:
                start = muted.pop()[0]
            muted.append((start, end))
        return muted

    def _lifted(self, start, end, regions):
        """What a drag takes back of the regions; one that only overlaps the rim of one makes it longer instead."""
        lifted = []
        for first, last in regions:
            overlap = self.x(min(end, last)) - self.x(max(start, first))
            if overlap <= 0:
                continue
            outside = self.x(end) - self.x(start) - overlap
            if overlap / (self.x(last) - self.x(first)) >= 0.8:
                lifted.append((first, last))
            elif overlap > CLOSE_PIXELS or outside <= 5:
                low, high = max(start, first), min(end, last)
                lifted.append((first if low - first <= SLIVER else low, last if last - high <= SLIVER else high))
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
        rim = self._rim(x) if edge is None else None
        inside = self.adjustable and self.range and self.range[0] <= self.time(x) <= self.range[1]
        track = int(event.position().y() // self.row_height)
        if edge is not None:
            self.drag = ("edge", edge)
        elif rim:
            self.drag = ("rim", rim)
        elif inside and 0 <= track < len(self.session.tracks):
            self.drag = ("paint", track)
        else:
            self.drag = ("click" if inside or self.editing else "new", x)

    def mouseMoveEvent(self, event):
        x = event.position().x()
        if not self.drag:
            near = self._edge(x) is not None or self._rim(x) is not None
            self.setCursor(Qt.CursorShape.SizeHorCursor if near else Qt.CursorShape.ArrowCursor)
            return
        kind, origin = self.drag
        if kind == "cut":
            self.cutting = tuple(sorted((self.time(origin), self.time(x))))
            self.lifting = self._lifted(*self.cutting, self._cuts_in_reach())
        elif self._is_click(kind, x):
            self.range = self.before
            self.moved_rim = self.painting = None
            self.unmuting = []
        elif kind == "paint":
            low, high = self.range
            self.painting = tuple(min(max(t, low), high) for t in sorted((self.time(self.pressed), self.time(x))))
            self.unmuting = self._lifted(*self.painting, self._muted(origin))
        elif kind == "rim":
            cut, side = origin
            now = self.time(self.x(cut[side]) + x - self.pressed)
            now = min(max(now, self.range[0]), self.range[1]) if self.range else now
            self.moved_rim = (min(now, cut[1]), cut[1]) if side == 0 else (cut[0], max(now, cut[0]))
        elif kind == "edge":
            other = self.before[1 - origin]
            now = self.time(self.x(self.before[origin]) + x - self.pressed)
            now = min(now, other - MIN_LENGTH) if origin == 0 else max(now, other + MIN_LENGTH)
            self.range = (now, other) if origin == 0 else (other, now)
        elif kind == "new":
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
        elif self._is_click(kind, event.position().x()):
            self.range = self.before
            self.moved_rim = self.painting = None
            self.unmuting = []
            self._click(self.pressed)
        elif kind == "paint":
            chosen, self.painting = self.painting, None
            unmuted, self.unmuting = self.unmuting, []
            if chosen:
                self.painted.emit(origin, unmuted or [chosen], bool(unmuted))
        elif kind == "rim":
            moved, self.moved_rim = self.moved_rim, None
            if moved:
                self.recut.emit(origin[0], moved)
        elif self.range[1] - self.range[0] < MIN_LENGTH:
            self.range = self.before
        elif kind == "edge":
            self.adjusted.emit(*self.range)
        else:
            chosen, self.range = self.range, None
            self.selected.emit(*chosen)
        self.update()

    def _is_click(self, kind, x):
        return kind == "click" or abs(x - self.pressed) <= (DRAG_PIXELS if kind in ("new", "paint") else CLICK_PIXELS)

    def _spans(self, start, end):
        zones = []
        if self.passage and self.range:
            low, high = self.range
            zones = [(max(a, low), min(b, high), tracks) for a, b, tracks in self.passage.zones if a < high and b > low]
        return spans(start, end, self.session_enabled(), zones)

    def _click(self, x):
        if self.adjustable and self.range:
            start, end = map(self.x, self.range)
            if start - BEFORE_START_PIXELS <= x <= start + min(CLOSE_PIXELS, (end - start) / 4):
                self.seek.emit(self.range[0])
                return
            if self._edge(x) == 1:
                self.seek.emit(max(self.range[0], self.range[1] - 1))
                return
        self.seek.emit(self.time(x))

    def update(self):
        self.picture = None
        super().update()

    def move_playhead(self, moment):
        """Only this line moves during playback, so the picture behind it is kept."""
        self.playhead = moment
        super().update()

    def paintEvent(self, _):
        if not self.picture or self.picture.deviceIndependentSize().toSize() != self.size():
            self.picture = QPixmap(self.size() * self.devicePixelRatioF())
            self.picture.setDevicePixelRatio(self.devicePixelRatioF())
            self.picture.fill(Qt.GlobalColor.transparent)
            with QPainter(self.picture) as painter:
                self._paint(painter)
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self.picture)
        if self.session and self.playhead is not None:
            painter.setPen(QPen(QColor("#ffffff"), 1))
            bottom = self.row_height * len(self.session.tracks)
            painter.drawLine(QPointF(self.x(self.playhead), 0), QPointF(self.x(self.playhead), bottom))

    def _paint(self, painter):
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

        cuts = without(self._shown_cuts(), self.lifting)
        if self.moved_rim:
            cuts = [self.moved_rim if cut == self.drag[1][0] else cut for cut in cuts]
        if self.lifting:
            shade(*self.cutting, LIFT)
        elif self.cutting:
            cuts.append(self.cutting)
        for first, last in cuts:
            shade(first, last, QColor(style.CANVAS))
            shade(first, last, CUT)

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        parts = self._spans(start, end)
        moments = np.linspace(start, end, width + 1)
        for track, env in enumerate(self.session.envelopes):
            peaks = self._peaks(env, moments)
            if self.fades and self.range == self.faded and any(track in enabled for _, _, enabled in parts):
                gains = [np.clip((moments - silent) / (full - silent), 0, 1) for silent, full in self.fades]
                inside = (moments >= self.range[0]) & (moments <= self.range[1])
                peaks = np.where(inside, peaks * np.min(gains, axis=0), peaks)
            middle = self.row_height * (track + 0.5)
            heights = np.maximum(0.5, np.sqrt(np.minimum(peaks, 1)) * self.row_height * 0.46).tolist()
            upper = [QPointF(x, middle - height) for x, height in enumerate(heights)]
            lower = [QPointF(x, middle + height) for x, height in enumerate(heights)]
            shape = QPolygonF(upper + lower[::-1])
            for first, last, enabled in parts:
                subtracted = track and -track in enabled
                painter.setBrush(track_color(track) if track in enabled else SUBTRACTED if subtracted else UNUSED)
                painter.save()
                painter.setClipRect(
                    QRectF(self.x(first), 0, self.x(last) - self.x(first), bottom), Qt.ClipOperation.IntersectClip
                )
                painter.drawPolygon(shape)
                painter.restore()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        if self.range == self.faded:
            self._paint_fades(painter)
        if self.painting:
            self._paint_switch(painter)

        for suggestion in self.session.suggestions or []:
            left, right = self.x(suggestion.start), self.x(suggestion.end)
            painter.fillRect(QRectF(left, 0, max(3, right - left), 4), SUGGESTED)

        painter.setPen(QPen(CLIP_POINT, 2))
        for _, moment in self.session.clips:
            painter.drawLine(QPointF(self.x(moment) - 1, 0), QPointF(self.x(moment) - 1, bottom))
        if self.range and self.adjustable:
            painter.setPen(QPen(ACCENT, 3))
            for value in self.range:
                painter.drawLine(QPointF(self.x(value), 0), QPointF(self.x(value), bottom))

        painter.setPen(QColor(style.FAINT))
        steps = (1, 2, 5, 10, 15, 30, 60, 120, 300)
        step = next((s for s in steps if s / (end - start) * width >= 90), 600)
        tick = math.ceil(start / step) * step
        while tick < end:
            painter.drawText(QPointF(self.x(tick) + 2, bottom + 17), clock(self.session, tick))
            tick += step

    def _peaks(self, env, moments):
        places = moments * ENV_RATE
        if places[-1] - places[0] < 2 * len(places):
            return np.interp(places - 0.5, np.arange(len(env)), env)
        return np.maximum.reduceat(env, np.minimum(places.astype(int), len(env) - 1))

    def _paint_switch(self, painter):
        track = self.drag[1]
        color = QColor(track_color(track) if self.unmuting else UNUSED)
        painter.setPen(QPen(color, 2))
        color.setAlpha(90)
        painter.setBrush(color)
        for first, last in self.unmuting or [self.painting]:
            painter.drawRect(
                QRectF(self.x(first), self.row_height * track + 2, self.x(last) - self.x(first), self.row_height - 4)
            )

    def _paint_fades(self, painter):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        half = self.row_height / 2
        for silent, full in self.fades:
            middle = (silent + full) / 2
            for track in heard(self._spans(middle, middle + 0.001)[0][2]):
                top = self.row_height * track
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
    misheard = Signal(str)

    def __init__(self):
        super().__init__(readOnly=True, undoRedoEnabled=False)
        self.words = []
        self.starts = []
        self.spoken = []
        self.current = None
        self.pressed = None
        self.passages = []
        self.suggestions = []
        self.muted = set()
        self.session = None
        self.top = None
        self.scrolled = False
        self.time_font = QFont(self.font())
        self.time_font.setFeature(QFont.Tag("tnum"), 1)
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
        self.passages, self.suggestions = session.passages, session.suggestions or []
        self.clear()
        cursor = QTextCursor(self.document())
        marks = list(session.clips)
        spaced = QTextBlockFormat()
        spaced.setLineHeight(150, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
        several = len(heard(session.enabled)) > 1
        indent = QFontMetricsF(self.time_font).horizontalAdvance("00:00:00") + 12
        stops = [indent]
        if several:
            bold = QFont(self.font())
            bold.setBold(True)
            indent += max(QFontMetricsF(bold).horizontalAdvance(session.names[i]) for i in heard(session.enabled)) + 12
            stops.append(indent)
        spaced.setTabPositions([QTextOption.Tab(stop, QTextOption.TabType.LeftTab) for stop in stops])
        spaced.setLeftMargin(indent)
        spaced.setTextIndent(-indent)
        cursor.beginEditBlock()
        cursor.setBlockFormat(spaced)

        def write(text, color, bold=False, font=None):
            style = QTextCharFormat()
            if font:
                style.setFont(font)
            style.setForeground(color)
            style.setFontWeight(700 if bold else 400)
            cursor.insertText(text, style)

        def write_marks(until):
            while marks and marks[0][1] <= until:
                write(f"Clipped at {clock(session, marks.pop(0)[1])}\n", CLIP_POINT, True)

        self.muted = session.muted_words(session.enabled)
        sources = {track: session.sources(track) for track in heard(session.enabled)}
        for start, track, line in to_lines(session, session.enabled):
            write_marks(start)
            write(f"{clock(session, start)}\t", QColor(style.FAINT), font=self.time_font)
            if several:
                write(f"{session.names[track]}\t", track_color(track), True)
            for word in line:
                color = MUTED_VOICE if word in self.muted else track_color(sources[track][word])
                self.starts.append(cursor.position())
                write(word[0], color)
                self.words.append((self.starts[-1], cursor.position(), word))
                write(" ", QColor(style.TEXT))
            write("\n", QColor(style.TEXT))
        write_marks(math.inf)
        cursor.endEditBlock()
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

        for i, (_, _, word) in enumerate(self.words):
            if word in self.muted:
                continue
            _, start, end = word
            middle = (start + end) / 2
            using = [p for p in self.passages if p.start < middle < p.end]
            used = len(using)
            if used and all(any(a < middle < b for a, b in p.cuts) for p in using):
                mark(i, CUT)
            elif used:
                color = QColor(ACCENT)
                color.setAlpha(min(120 + 60 * (used - 1), 240))
                mark(i, color)
            elif any(s.covers(middle) for s in self.suggestions):
                mark(i, SUGGESTED_TEXT)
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

    def contextMenuEvent(self, event):
        position = self.cursorForPosition(event.pos()).position()
        for start, end, word in self.words:
            if not start <= position <= end:
                continue
            for part in spelling.WORD.finditer(word[0]):
                if part.start() <= position - start <= part.end():
                    menu = QMenu(self)
                    menu.addAction(f"Always replace “{part[0]}” with…", lambda heard=part[0]: self.misheard.emit(heard))
                    menu.popup(event.globalPos())
                    return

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

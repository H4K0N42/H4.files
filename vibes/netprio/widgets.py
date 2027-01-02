import math
from itertools import groupby, pairwise

from PySide6.QtCore import QLineF, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QAbstractButton, QSizePolicy, QWidget

import theme

DOWN = QColor(theme.BLUE)
UP = QColor(theme.GREEN)
OTHERS_DOWN = QColor(theme.ERROR)
OTHERS_UP = QColor(theme.WARNING)
LEVELS = [("low", "Low"), ("normal", "Normal"), ("high", "High"), ("critical", "Critical")]
LEVEL_COLORS = {"low": theme.TEXT, "normal": theme.TEXT, "high": theme.BLUE, "critical": theme.WARNING}


def sized(font, pixels, weight=None, tabular=False):
    font = QFont(font)
    font.setPixelSize(pixels)
    if weight:
        font.setWeight(weight)
    if tabular:
        font.setFeature(QFont.Tag("tnum"), 1)
    return font


MEBIBYTE = 8 * 2**20


def short(number):
    if number < 0.005:
        return "0"
    return f"{number:.2f}" if number < 1 else f"{number:.1f}" if number < 100 else f"{number:.0f}"


def bits(rate):
    return f"{short(rate / 1e6)} Mbit/s"


def octets(rate):
    if 0 < rate < 0.1 * MEBIBYTE:
        return f"{rate / 8192:.0f} KiB/s"
    return f"{short(rate / MEBIBYTE)} MiB/s"


def size(amount):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if amount < 1000:
            return f"{amount:.0f} {unit}" if unit in ("B", "KiB") or amount >= 100 else f"{amount:.1f} {unit}"
        amount /= 1024
    return f"{amount:.2f} TiB"


class Priority(QWidget):
    chosen = Signal(str)

    def __init__(self):
        super().__init__()
        self.value = "normal"
        self.effective = "normal"
        self.yields = False
        self.hovered = None
        self.setFixedSize(272, 30)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def show_level(self, value, effective, yields):
        yields = value == "low" and bool(yields)
        if (value, effective, yields) != (self.value, self.effective, self.yields):
            self.value, self.effective, self.yields = value, effective, yields
            self.update()

    def _box(self, i):
        width = (self.width() - 4) / len(LEVELS)
        return QRectF(2 + i * width, 2, width, self.height() - 4)

    def _at(self, position):
        return max(0, min(len(LEVELS) - 1, int((position.x() - 2) / ((self.width() - 4) / len(LEVELS)))))

    def mouseMoveEvent(self, event):
        self.hovered = self._at(event.position())
        self.update()

    def leaveEvent(self, event):
        self.hovered = None
        self.update()

    def mousePressEvent(self, event):
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.chosen.emit(LEVELS[self._at(event.position())][0])

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.FIELD))
        painter.drawRoundedRect(QRectF(self.rect()), 8, 8)
        painter.setFont(sized(self.font(), 12, QFont.Weight.Medium))
        for i, (level, label) in enumerate(LEVELS):
            box = self._box(i)
            if level == self.value:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(theme.ERROR_FIELD if self.yields else theme.PRESSED))
                painter.drawRoundedRect(box, 6, 6)
                painter.setPen(QColor(theme.ERROR if self.yields else LEVEL_COLORS[level]))
            elif level == self.effective:
                painter.setPen(QColor(theme.PRIMARY))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)
                painter.setPen(QColor(LEVEL_COLORS[level]))
            else:
                painter.setPen(QColor(theme.TEXT if i == self.hovered else theme.FAINT))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, label)


class Switch(QAbstractButton):
    def __init__(self, text):
        super().__init__(text=text)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self):
        return QSize(44 + self.fontMetrics().horizontalAdvance(self.text()), 34)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(0, self.height() / 2 - 9, 30, 18)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(theme.PRIMARY if self.isChecked() else theme.INPUT))
        painter.drawRoundedRect(track, 9, 9)
        painter.setBrush(QColor(theme.BACKGROUND if self.isChecked() else theme.MUTED))
        painter.drawEllipse(
            QPointF(track.right() - 9 if self.isChecked() else track.left() + 9, track.center().y()), 7, 7
        )
        painter.setPen(QColor(theme.TEXT if self.underMouse() else theme.MUTED))
        painter.drawText(self.rect().adjusted(42, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, self.text())


class Graph(QWidget):
    LEFT, RIGHT, BOTTOM, TOP = 74, 86, 22, 8

    def __init__(self):
        super().__init__()
        self.curves = []
        self.capacity = None
        self.hovered = None
        self.setMinimumHeight(150)
        self.setMouseTracking(True)

    def show_points(self, points, others, capacity):
        count = max(len(points), len(others))
        self.curves = [
            ([None] * (count - len(series)) + [point and point[way] for point in series], color)
            for series, colors in ((points, (DOWN, UP)), (others, (OTHERS_DOWN, OTHERS_UP)))
            for way, color in enumerate(colors)
            if series
        ]
        self.capacity = capacity
        self.update()

    def mouseMoveEvent(self, event):
        self.hovered = event.position().x()
        self.update()

    def leaveEvent(self, event):
        self.hovered = None
        self.update()

    @staticmethod
    def scale(peak):
        peak = max(peak / MEBIBYTE, 0.1)
        step = 10 ** math.floor(math.log10(peak / 2))
        step = next(step * factor for factor in (1, 2, 2.5, 5, 10) if step * factor * 3 >= peak)
        return step * MEBIBYTE, math.ceil(peak / step) * step * MEBIBYTE

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(
            self.LEFT, self.TOP, self.width() - self.LEFT - self.RIGHT, self.height() - self.TOP - self.BOTTOM
        )
        peak = max((rate for rates, _ in self.curves for rate in rates if rate is not None), default=0)
        step, top = self.scale(peak * 1.05)

        painter.setFont(sized(self.font(), 12, tabular=True))
        lines = round(top / step)
        for i in range(lines + 1):
            y = area.bottom() - i * step / top * area.height()
            painter.setPen(QColor(theme.BORDER))
            painter.drawLine(QPointF(area.left(), round(y) + 0.5), QPointF(area.right(), round(y) + 0.5))
            painter.setPen(QColor(theme.FAINT))
            left, right = f"{i * step / MEBIBYTE:.4g}", short(i * step / 1e6)
            if i == lines:
                left, right = f"{left} MiB/s", f"{right} Mbit/s"
            box = QRectF(0, y - 8, self.LEFT - 10, 16)
            painter.drawText(box, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, left)
            box = QRectF(area.right() + 10, y - 8, self.RIGHT - 10, 16)
            painter.drawText(box, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, right)
        measured = len(self.curves[0][0]) if self.curves else 0
        count = max(2, measured)
        for minutes in range(int((count - 1) / 60) + 1):
            x = area.right() - minutes * 60 / (count - 1) * area.width()
            box = QRectF(x - 40, area.bottom() + 5, 80, 16)
            align = Qt.AlignmentFlag.AlignHCenter
            if minutes == 0:
                box, align = QRectF(x - 80, area.bottom() + 5, 80, 16), Qt.AlignmentFlag.AlignRight
            elif x < area.left() + 20:
                box, align = QRectF(area.left(), area.bottom() + 5, 80, 16), Qt.AlignmentFlag.AlignLeft
            painter.drawText(box, align, "now" if minutes == 0 else f"{minutes} min ago")
        if measured < 2:
            return

        def across(i):
            return area.left() + i / (count - 1) * area.width()

        def spot(i, rate):
            return QPointF(across(i), area.bottom() - min(1, rate / top) * area.height())

        if self.capacity and self.capacity < top:
            y = area.bottom() - self.capacity / top * area.height()
            painter.setPen(QPen(QColor(theme.FAINT), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))

        for rates, color in reversed(self.curves):
            spots = [None if rate is None else spot(i, rate) for i, rate in enumerate(rates)]
            shade = QPainterPath()
            for known, run in groupby(spots, lambda point: point is not None):
                if known:
                    run = list(run)
                    bottom = [QPointF(end.x(), area.bottom()) for end in (run[-1], run[0])]
                    shade.addPolygon(QPolygonF(run + bottom))
            gradient = QLinearGradient(0, area.top(), 0, area.bottom())
            strong, weak = QColor(color), QColor(color)
            strong.setAlpha(60 if color == DOWN else 35)
            weak.setAlpha(4)
            gradient.setColorAt(0, strong)
            gradient.setColorAt(1, weak)
            painter.fillPath(shade, gradient)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
            # One path of 300 points costs five times as much as its segments.
            painter.drawLines([QLineF(a, b) for a, b in pairwise(spots) if a is not None and b is not None])

        if self.hovered is not None and area.left() <= self.hovered <= area.right():
            i = round((self.hovered - area.left()) / area.width() * (count - 1))
            x = across(i)
            rates = [(rates[i], color) for rates, color in self.curves if rates[i] is not None]
            painter.setPen(QColor(theme.FAINT))
            painter.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            painter.setPen(QPen(QColor(theme.BACKGROUND), 2))
            for rate, color in reversed(rates):
                painter.setBrush(color)
                painter.drawEllipse(spot(i, rate), 4.5, 4.5)
            self.tip(painter, area, x, rates, count - 1 - i)

    def tip(self, painter, area, x, rates, ago):
        box = QRectF(x + 12, area.top() + 6, 196, 30 + 18 * len(rates))
        if box.right() > area.right():
            box.moveRight(x - 12)
        painter.setPen(QColor(theme.INPUT))
        painter.setBrush(QColor(theme.POPOVER))
        painter.drawRoundedRect(box, 8, 8)
        when = "now" if not ago else f"{ago} s ago" if ago < 60 else f"{ago // 60}:{ago % 60:02} min ago"
        lines = [(when, None), *((f"{octets(rate)}   {bits(rate)}", color) for rate, color in rates)]
        for i, (text, color) in enumerate(lines):
            row = QRectF(box.left() + 12, box.top() + 7 + i * 18, box.width() - 24, 18)
            if color:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(color)
                painter.drawEllipse(QPointF(row.left() + 4, row.center().y()), 3.5, 3.5)
                painter.setPen(QColor(theme.TEXT))
                row.adjust(16, 0, 0, 0)
            else:
                painter.setPen(QColor(theme.MUTED))
            painter.drawText(row, Qt.AlignmentFlag.AlignVCenter, text)


class Share(QWidget):
    """A bar for how much of the largest amount something is, split into download and upload."""

    def __init__(self):
        super().__init__()
        self.parts = (0, 0)
        self.setFixedHeight(6)

    def show_parts(self, down, up):
        self.parts = (down, up)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), 3, 3)
        painter.setClipPath(clip)
        painter.fillRect(self.rect(), QColor(theme.INPUT))
        x = 0
        for part, color in zip(self.parts, (DOWN, UP)):
            painter.fillRect(QRectF(x, 0, part * self.width(), 6), color)
            x += part * self.width()

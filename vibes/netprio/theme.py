"""The dark theme of T3 Code, with its translucent whites mixed into the black background."""

import os

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette

BACKGROUND = "#000000"
CARD = "#0a0a0a"
POPOVER = "#111111"
ACCENT = "#0a0a0a"
SELECTED = "#141414"
BORDER = "#141414"
INPUT = "#1c1c1c"
FIELD = "#090909"
PRESSED = "#1f1f1f"
TEXT = "#f5f5f5"
MUTED = "#a3a3a3"
FAINT = "#737373"
PRIMARY = "#3f6bf0"
PRIMARY_HOVER = "#395fd6"
BLUE = "#7c9bff"
GREEN = "#34d399"
WARNING = "#fbbf24"
ERROR = "#f87171"
ORANGE = "#fb923c"
ERROR_FIELD = "#3a1616"

SHEET = f"""
QWidget {{ background: transparent; color: {TEXT}; }}
QWidget#window {{ background: {BACKGROUND}; }}
QFrame#row {{ border-radius: 8px; }}
QFrame#row:hover {{ background: {ACCENT}; }}
QFrame#row[selected="true"] {{ background: {SELECTED}; }}
QFrame#row[state="slowed"] {{ background: #1c1004; }}
QFrame#row[state="slowed"]:hover {{ background: #241506; }}
QFrame#row[state="slowed"][selected="true"] {{ background: #2e1b08; }}
QFrame#row[state="blocked"] {{ background: #1f0a0a; }}
QFrame#row[state="blocked"]:hover {{ background: #280e0e; }}
QFrame#row[state="blocked"][selected="true"] {{ background: #321212; }}
QFrame#popup {{ background: {POPOVER}; border: 1px solid {INPUT}; border-top-color: #232323; border-radius: 8px; }}
QFrame#group {{ background: {FIELD}; border-radius: 8px; }}

QLabel#title {{ font-size: 18px; font-weight: 600; }}
QLabel#hint {{ color: {MUTED}; font-size: 13px; }}
QLabel#column {{ color: {FAINT}; font-size: 12px; font-weight: 500; }}
QLabel#sub {{ color: {FAINT}; font-size: 12px; }}
QLabel#sub[blocked="true"] {{ color: {ERROR}; }}
QLabel#number[faint="true"] {{ color: {FAINT}; }}
QLabel#slowed {{ color: {ORANGE}; }}
QLabel#bits {{ color: {MUTED}; }}

QPushButton {{
  background: {FIELD}; border: 1px solid {INPUT}; border-radius: 8px;
  padding: 0 11px; min-height: 30px; font-size: 14px; font-weight: 500;
}}
QPushButton:hover {{ background: #121212; }}
QPushButton#main {{ background: {PRIMARY}; border-color: {PRIMARY}; color: white; }}
QPushButton#main:hover {{ background: {PRIMARY_HOVER}; border-color: {PRIMARY_HOVER}; }}
QPushButton#ghost, QPushButton#small, QPushButton#limit {{ background: transparent; border-color: transparent; color: {MUTED}; }}
QPushButton#small, QPushButton#limit {{ min-height: 26px; padding: 0 8px; border-radius: 6px; font-size: 12px; }}
QPushButton#ghost:hover, QPushButton#small:hover, QPushButton#limit:hover {{ background: {PRESSED}; color: {TEXT}; }}
QPushButton#small {{ font-size: 13px; }}
QPushButton#limit {{ color: {FAINT}; text-align: left; }}
QPushButton#limit[on="true"] {{ background: {FIELD}; border-color: {INPUT}; color: {TEXT}; }}
QPushButton#tab {{
  background: transparent; border: none; border-radius: 6px;
  min-height: 28px; padding: 0 12px; color: {MUTED}; font-size: 13px;
}}
QPushButton#tab:hover {{ background: #101010; }}
QPushButton#tab:checked {{ background: {PRESSED}; color: {TEXT}; }}

QLineEdit {{
  background: {FIELD}; border: 1px solid {INPUT}; border-radius: 8px; padding: 0 11px; min-height: 30px;
  selection-background-color: {PRIMARY};
}}
QLineEdit:focus {{ border-color: {PRIMARY}; }}
QLineEdit:disabled {{ color: {FAINT}; }}
QLineEdit#search {{ font-size: 13px; }}

QScrollArea {{ border: none; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #5c5c5c; border-radius: 3px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: {FAINT}; }}
QScrollBar[idle="true"]::handle:vertical {{ background: transparent; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; background: none; }}

QMenu {{ background: {POPOVER}; border: 1px solid {INPUT}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 6px 12px; border-radius: 6px; }}
QMenu::item:selected {{ background: {PRESSED}; }}
QToolTip {{ background: {POPOVER}; color: {TEXT}; border: 1px solid {INPUT}; padding: 4px 6px; font-size: 12px; }}
"""


def apply(app):
    added = QFontDatabase.addApplicationFont(os.environ.get("NETPRIO_FONT", ""))
    font = QFont(QFontDatabase.applicationFontFamilies(added)[0] if added >= 0 else "Sans")
    font.setPixelSize(14)
    app.setFont(font)
    app.setStyle("Fusion")
    palette = QPalette(QColor(POPOVER), QColor(BACKGROUND))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(PRIMARY))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(FAINT))
    app.setPalette(palette)
    app.setStyleSheet(SHEET)

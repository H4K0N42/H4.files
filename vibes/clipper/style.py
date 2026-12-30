import os

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette

# The stock dark theme of T3 Code.
CANVAS = "#000000"
SURFACE = "#0c0c0d"
RAISED = "#191a1d"
HOVER = "#232428"
BORDER = "#1f2023"
INPUT = "#303136"
TEXT = "#f5f5f5"
MUTED = "#a3a3a3"
FAINT = "#6b6b70"
PRIMARY = "#3f6bf0"
PRIMARY_HOVER = "#5a81f5"
ERROR = "#f87171"
KEEP = "#f0b429"
SUGGESTED = "#c084fc"

SHEET = f"""
QWidget {{ background: transparent; color: {TEXT}; }}
QWidget#window, QMessageBox, QInputDialog, QMenu {{ background: {CANVAS}; }}
QFrame#side {{ background: {CANVAS}; }}
QFrame#left {{ border-right: 1px solid {BORDER}; }}
QFrame#card {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px; }}

QFrame#toast {{ background: {RAISED}; border: 1px solid {INPUT}; border-radius: 12px; }}

QLabel#title {{ font-size: 18px; font-weight: 600; }}
QLabel#section {{ color: {MUTED}; font-size: 13px; font-weight: 500; }}
QLabel#hint {{ color: {MUTED}; font-size: 13px; }}
QLabel#error {{ color: {ERROR}; font-size: 13px; }}

QPushButton {{
  background: {RAISED}; border: 1px solid {INPUT}; border-radius: 8px;
  padding: 0 14px; min-height: 34px; font-weight: 500;
}}
QPushButton:hover {{ background: {HOVER}; }}
QPushButton:disabled {{ color: {FAINT}; background: {SURFACE}; border-color: {BORDER}; }}
QPushButton#main {{ background: {PRIMARY}; border-color: {PRIMARY}; color: white; }}
QPushButton#main:hover {{ background: {PRIMARY_HOVER}; }}
QPushButton#main:disabled {{ background: {RAISED}; border-color: {BORDER}; color: {FAINT}; }}
QPushButton#quiet {{ background: transparent; border-color: transparent; color: {MUTED}; padding: 0 10px; }}
QPushButton#quiet:hover {{ background: {RAISED}; color: {TEXT}; }}
QPushButton#quiet:disabled {{ color: #3d3d42; }}
QPushButton#danger {{ background: #2a1517; border-color: #5c2529; color: {ERROR}; }}
QPushButton#danger:hover {{ background: #3b1a1d; border-color: #7f3036; }}
QPushButton#danger:disabled {{ background: {SURFACE}; border-color: {BORDER}; color: {FAINT}; }}
QPushButton#keep {{ background: #2b1f0e; border-color: #5e4519; color: {KEEP}; }}
QPushButton#keep:hover {{ background: #3a2a12; border-color: #80602a; }}
QPushButton#small {{
  background: transparent; border-color: transparent; color: {MUTED};
  padding: 0 8px; min-height: 26px; border-radius: 6px; font-size: 13px;
}}
QPushButton#small:hover {{ background: {HOVER}; color: {TEXT}; }}
QPushButton#chip, QPushButton#chipAdd {{ background: transparent; min-height: 30px; border-radius: 15px; color: {MUTED}; font-size: 13px; }}
QPushButton#chip:hover, QPushButton#chipAdd:hover {{ background: {RAISED}; color: {TEXT}; }}
QPushButton#chipAdd {{ border: 1px dashed {FAINT}; }}
QPushButton#suggestion {{
  background: transparent; border-color: #5b3f7a; color: {SUGGESTED};
  min-height: 28px; border-radius: 14px; font-size: 13px;
}}
QPushButton#suggestion:hover {{ background: #22172e; }}
QPushButton#chip:checked {{ background: {PRIMARY}; border-color: {PRIMARY}; color: white; }}

QLineEdit {{
  background: {CANVAS}; border: 1px solid {INPUT}; border-radius: 8px; padding: 0 12px; min-height: 38px;
  selection-background-color: {PRIMARY};
}}
QLineEdit#chipInput {{ min-height: 30px; border-radius: 15px; font-size: 13px; }}
QLineEdit:focus {{ border-color: {PRIMARY}; }}
QTextEdit {{ background: transparent; border: none; padding: 8px 12px; selection-background-color: #2b4aa8; }}
QListWidget {{ border: none; outline: none; }}
QScrollArea {{ border: none; }}

QSlider::groove:horizontal {{ height: 4px; background: {INPUT}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {PRIMARY}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 14px; margin: -5px 0; border-radius: 7px; background: {TEXT}; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {INPUT}; border-radius: 3px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: {FAINT}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px 0; }}
QScrollBar::handle:horizontal {{ background: {INPUT}; border-radius: 3px; min-width: 32px; }}
QScrollBar::handle:horizontal:hover {{ background: {FAINT}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ width: 0; height: 0; background: none; }}

QMenu {{ border: 1px solid {INPUT}; border-radius: 8px; padding: 4px; }}
QMenu::item {{ padding: 7px 14px; border-radius: 6px; }}
QMenu::item:selected {{ background: {RAISED}; }}
QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {INPUT}; padding: 4px 6px; }}
"""


def apply(app):
    family = "Sans"
    added = QFontDatabase.addApplicationFont(os.environ.get("CLIPPER_FONT", ""))
    if added >= 0:
        family = QFontDatabase.applicationFontFamilies(added)[0]
    font = QFont(family)
    font.setPixelSize(14)
    app.setFont(font)
    app.setStyle("Fusion")
    palette = QPalette(QColor(RAISED), QColor(CANVAS))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(PRIMARY))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(FAINT))
    app.setPalette(palette)
    app.setStyleSheet(SHEET)

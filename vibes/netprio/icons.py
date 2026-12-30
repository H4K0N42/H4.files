import os
import re
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap

import theme

FIXED = {"#system": "System", "#containers": "Docker & VMs"}


def data_folders():
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    folders = [home, *os.environ.get("XDG_DATA_DIRS", "/usr/share").split(":")]
    # Qt looks through every folder for every icon, even those that do not exist.
    return list(dict.fromkeys(os.path.realpath(folder) for folder in folders if folder and os.path.isdir(folder)))


class Icons:
    """Names and icons of programs, taken from their desktop entries."""

    def __init__(self):
        self.entries = {}
        self.pixmaps = {}
        folders = data_folders()
        QIcon.setThemeSearchPaths([path for folder in folders if os.path.isdir(path := f"{folder}/icons")])
        QIcon.setThemeName("hicolor")
        QIcon.setFallbackThemeName("Adwaita")
        QIcon.setFallbackSearchPaths([path for folder in folders if os.path.isdir(path := f"{folder}/pixmaps")])
        for folder in reversed(folders):
            for path in Path(folder, "applications").glob("**/*.desktop"):
                self.read(path)

    def read(self, path):
        entry, inside = {}, False
        try:
            with open(path, errors="replace") as file:
                for line in file:
                    if line.startswith("["):
                        if inside:
                            break
                        inside = line.strip() == "[Desktop Entry]"
                    elif inside and "=" in line:
                        field, _, value = line.partition("=")
                        entry[field.strip()] = value.strip()
        except OSError:
            return
        if entry.get("NoDisplay") == "true" or "Name" not in entry:
            return
        found = (entry["Name"], entry.get("Icon", ""))
        command = entry.get("Exec", "")
        if game := re.search(r"steam://rungameid/(\d+)", command):
            self.entries[f"steam_app_{game[1]}"] = found
            return
        words = [word.strip('"') for word in command.split() if "=" not in word and word != "env"]
        weak = os.path.basename(words[0]).lower() if words else ""
        if weak and weak not in ("bash", "sh", "flatpak", "python3", "steam", "xdg-open"):
            self.entries.setdefault(weak, found)
        for key in (path.stem, entry.get("StartupWMClass", "")):
            if key:
                self.entries[key.lower()] = found

    def find(self, key):
        if key in self.entries:
            return self.entries[key]
        for other in (f"{key}-browser", key.removesuffix("-bin"), key.partition("-")[0]):
            if len(other) > 2 and other in self.entries:
                return self.entries[other]
        return next(
            (
                entry
                for name, entry in self.entries.items()
                if name.rpartition(".")[2] == key or name.startswith(f"{key}-")
            ),
            None,
        )

    def name(self, key, name):
        if key in FIXED:
            return FIXED[key]
        entry = self.entries.get(key)
        return entry[0] if entry else name

    def pixmap(self, key, name, size, ratio):
        if (key, size, ratio) not in self.pixmaps:
            self.pixmaps[key, size, ratio] = self.draw(key, name, size, ratio)
        return self.pixmaps[key, size, ratio]

    def draw(self, key, name, size, ratio):
        entry = None if key in FIXED else self.find(key)
        wanted = (entry[1] if entry else "") or key.replace("steam_app_", "steam_icon_")
        icon = QIcon(wanted) if wanted.startswith("/") else QIcon.fromTheme(wanted)
        pixmap = icon.pixmap(icon.actualSize(QPixmap(256, 256).size()), 1.0) if not icon.isNull() else QPixmap()
        made = QPixmap(int(size * ratio), int(size * ratio))
        made.setDevicePixelRatio(ratio)
        made.fill(Qt.GlobalColor.transparent)
        painter = QPainter(made)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        if not pixmap.isNull():
            wide = int(size * ratio)
            pixmap = pixmap.scaled(
                wide, wide, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            pixmap.setDevicePixelRatio(ratio)
            left, top = (size - pixmap.width() / ratio) / 2, (size - pixmap.height() / ratio) / 2
            painter.drawPixmap(QPointF(left, top), pixmap)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.INPUT))
            painter.drawRoundedRect(QRectF(0, 0, size, size), 6, 6)
            painter.setPen(QColor(theme.MUTED))
            font = painter.font()
            font.setPixelSize(int(size * 0.5))
            font.setWeight(font.Weight.DemiBold)
            painter.setFont(font)
            painter.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, name.lstrip("#.")[:1].upper())
        painter.end()
        return made

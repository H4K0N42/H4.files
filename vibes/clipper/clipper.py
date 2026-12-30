import contextlib
import math
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QFile, QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QScrollArea,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import audio
import cache
import library
import sounds
import spelling
import style
import suggest
from controls import ClipList, ElidedLabel, FolderPicker, FoundClips, RecentFolders, SelectionBar, SuggestionBar, Toast, TrackButtons, button
from widgets import Timeline, TimelineScroll, Transcript, clock, to_lines

CLIPS = Path.home() / "Videos/Clips"
QUEUE = Path(os.environ.get("CLIPPER_QUEUE") or Path.home() / "Videos/Clips/Queue")
VISIBLE_SECONDS = 30
ENDING_SECONDS = 20
CONTEXT_SECONDS = 5
TAIL_SECONDS = 1.5
FOUND_CLIPS = 5
RIM_SECONDS = 0.1
SPLICE_SECONDS = 0.1
FADE_SECONDS = 0.2
PADDING = 0.15
PICK_GUIDE = "Select text to choose a passage. Click a word to listen from there, right-click it if it is always misheard."
ADJUST_GUIDE = "Click to play from there. Drag the edges to move them. Left-drag over a track: on or off there. Right-drag: cut out."
CUT_GUIDE = "Drag the red edges to move them. Right-drag over red brings that piece back, right-click all of it."


@dataclass
class Passage:
    start: float
    end: float
    tracks: set
    words: list
    cuts: list = field(default_factory=list)
    zones: list = field(default_factory=list)
    same: list = field(default_factory=list)

    @property
    def length(self):
        return sum(b - a for a, b in audio.kept(self.start, self.end, self.cuts))

    def cut(self, start, end):
        start, end = max(start, self.start), min(end, self.end)
        if end - start < 0.02:
            return
        apart = [(a, b) for a, b in self.cuts if b < start or a > end]
        joined = [(a, b) for a, b in self.cuts if not (b < start or a > end)]
        self.cuts = sorted([*apart, (min([start, *(a for a, _ in joined)]), max([end, *(b for _, b in joined)]))])

    def restore(self, regions):
        self.cuts = audio.without(self.cuts, regions)

    def switch(self, track, start, end, on, combined):
        # At the rim it goes on behind it, so that moving the rim later does not leave a gap.
        start = -math.inf if start <= self.start + RIM_SECONDS else start
        end = math.inf if end >= self.end - RIM_SECONDS else end
        zones = []
        for first, last, tracks in audio.spans(-math.inf, math.inf, self.tracks, self.zones):
            middle = (max(first, start), min(last, end))
            if middle[0] >= middle[1]:
                zones.append((first, last, tracks))
                continue
            zones += [(first, middle[0], tracks), (*middle, audio.switched(tracks, track, on, combined))]
            zones.append((middle[1], last, tracks))
        self.zones = [zone for zone in zones if zone[0] < zone[1] and zone[2] != self.tracks]

    def recut(self, old, new):
        self.cuts = [cut for cut in self.cuts if cut != old]
        self.cut(*new)


def adjust_guide(passage):
    return CUT_GUIDE if passage.cuts else ADJUST_GUIDE


class History:
    """Keeps the same Passage objects, so that references to them stay valid after an undo."""

    def __init__(self, session):
        self.session = session
        self.clear()

    def clear(self):
        self.past, self.future, self.floor = [], [], 0

    def _state(self):
        return [(p, dict(vars(p), tracks=set(p.tracks), cuts=list(p.cuts))) for p in self.session.passages]

    def remember(self):
        self.past.append(self._state())
        self.future.clear()

    def step(self, back):
        source, target = (self.past, self.future) if back else (self.future, self.past)
        if len(source) <= (self.floor if back else 0):
            return False
        target.append(self._state())
        state = source.pop()
        for passage, values in state:
            vars(passage).update(values, tracks=set(values["tracks"]), cuts=list(values["cuts"]))
        self.session.passages = [passage for passage, _ in state]
        return True


class Jobs(QObject):
    finished = Signal(object, object, object)

    def __init__(self):
        super().__init__()
        self.finished.connect(lambda done, result, error: done(result, error))

    def run(self, work, done):
        def target():
            try:
                result, error = work(), None
            except Exception as problem:
                result, error = None, problem
            self.finished.emit(done, result, error)

        threading.Thread(target=target, daemon=True).start()


class Feed(threading.Thread):
    """Hands the sound over in small blocks, so that what has not been heard yet can still be exchanged."""

    def __init__(self, pipe, sound):
        super().__init__(daemon=True)
        self.pipe, self.sound = pipe, sound
        self.at = self.fed = 0
        self.finished = False
        self.lock = threading.Lock()

    def run(self):
        with contextlib.suppress(OSError), self.pipe:
            while block := self._next():
                self.pipe.write(block)
                self.pipe.flush()

    def _next(self):
        with self.lock:
            block = self.sound[self.at : self.at + audio.RATE // 50]
            self.at += len(block)
            self.fed += len(block)
            self.finished = not len(block)
        return block.tobytes()

    def exchange(self, sound, since):
        """Goes on with `sound`, which begins where `since` frames had been handed over."""
        with self.lock:
            if self.finished:
                return False
            self.sound, self.at = sound, self.fed - since
            return True


class Player(QObject):
    moved = Signal(object)

    def __init__(self):
        super().__init__()
        self.process = None
        self.stretcher = None
        self.feed = None
        self.parts = []
        self.timer = QTimer(self, interval=30)
        self.timer.timeout.connect(self._tick)

    def play(self, sound, parts, speed=1):
        self.stop()
        if not len(sound):
            return
        command = ["pw-cat", "--playback", "--raw", "--rate", str(audio.RATE), "--channels", "2", "--format", "f32", "-"]
        self.parts, self.speed, self.began = parts, speed, time.monotonic()
        pipes = {"stdin": subprocess.PIPE, "stderr": subprocess.DEVNULL}
        if speed == 1:
            self.process = subprocess.Popen(command, **pipes)
        else:
            stretch = ["ffmpeg", "-nostdin", "-v", "error", *audio.raw(), "-i", "-"]
            stretch += ["-af", f"atempo={speed}", *audio.raw(), "-"]
            self.stretcher = subprocess.Popen([*map(str, stretch)], stdout=subprocess.PIPE, **pipes)
            self.process = subprocess.Popen(command, **{**pipes, "stdin": self.stretcher.stdout})
            self.stretcher.stdout.close()
        self.feed = Feed((self.stretcher or self.process).stdin, sound)
        self.feed.start()
        self.timer.start()

    @property
    def playing(self):
        return self.process is not None

    def stop(self):
        if self.process:
            for process in filter(None, (self.process, self.stretcher)):
                process.kill()
                process.wait()
            self.process = self.stretcher = self.feed = None
            self.timer.stop()
            self.moved.emit(None)

    def ahead(self):
        """How many frames cannot be changed anymore, and the moment they reach to."""
        if not self.playing or self.speed != 1 or not self.parts:
            return None
        fed = self.feed.fed
        return fed, self._moment(fed / audio.RATE)

    def splice(self, sound, parts, fed):
        """Replaces everything after the first `fed` frames without interrupting the playback."""
        if not self.feed.exchange(sound, fed):
            return False
        moment = self._moment(fed / audio.RATE)
        self.parts = [(start, min(end, moment)) for start, end in self.parts if start < moment] + parts
        return True

    def _moment(self, passed):
        for start, end in self.parts:
            if passed <= end - start:
                break
            passed -= end - start
        return min(start + passed, end)

    def _tick(self):
        if self.process.poll() is not None:
            self.stop()
        elif self.parts:
            self.moved.emit(self._moment((time.monotonic() - self.began) * self.speed))


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Clipper")
        self.resize(1200, 860)
        self.jobs = Jobs()
        self.player = Player()
        self.settings = QSettings("clipper", "clipper")
        self.sessions = []
        self.session = None
        self.active = None
        self.position = None
        self.seen = set()
        self.waiting = {}
        self.loading = False
        self.measuring = False
        self.unwritten = {}
        self.writing = None
        self.suggesting = None
        self.model_loaded = self.model_loading = False
        self.model_error = ""
        self.passage = None
        self.sound = None
        self.render_id = 0
        self.saving = False
        self.parts = []
        self.wanted = None
        self.confirmed = False
        self.free = False
        self.resume_at = None
        self.changed_at = None
        self.matches = (None, [])

        self.setObjectName("window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._build()
        self.toast = Toast(self)
        self.player.moved.connect(self._playhead)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, self._space)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self._escape)
        for keys in ("Return", "Enter", "Ctrl+Return", "Ctrl+S"):
            QShortcut(QKeySequence(keys), self, self._confirm)
        for keys, action in (
            ("Delete", self._delete),
            ("Right", self._next_clip),
            ("Left", lambda: self._next_clip(-1)),
            *((str(i + 1), partial(self._pick_suggestion, i)) for i in range(suggest.MOST)),
        ):
            QShortcut(QKeySequence(keys), self, partial(self._on_select_page, action), autoRepeat=False)
        QShortcut(QKeySequence("Ctrl+Z"), self, lambda: self._undo(True))
        QShortcut(QKeySequence("Ctrl+Shift+S"), self, lambda: self.finish_button.click())
        QShortcut(QKeySequence("Ctrl+Y"), self, lambda: self._undo(False))
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, lambda: self._undo(False))

        self.tempo_timer = QTimer(self, singleShot=True, interval=120)
        self.tempo_timer.timeout.connect(self._apply_tempo)
        self.render_timer = QTimer(self, singleShot=True, interval=300)
        self.render_timer.timeout.connect(self._render)
        self.queue_timer = QTimer(self, interval=1000)
        self.queue_timer.timeout.connect(self._scan)
        self.queue_timer.start()
        cache.prune(QUEUE.glob("*.mp4"))
        self._scan()

    def _build(self):
        self.pages = QStackedWidget()
        self.pages.addWidget(self._select_page())
        self.pages.addWidget(self._edit_page())
        self.pages.addWidget(self._empty_page())
        self.pages.setCurrentIndex(2)
        outer = QHBoxLayout(self, spacing=0)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._sidebar())
        outer.addWidget(self.pages, 1)

    def _sidebar(self):
        side = QFrame(objectName="left")
        side.setFixedWidth(232)
        box = QVBoxLayout(side, spacing=10)
        box.setContentsMargins(12, 20, 12, 16)
        heading = QLabel("Clips", objectName="section")
        heading.setContentsMargins(12, 0, 0, 0)
        box.addWidget(heading)
        self.clip_list = ClipList()
        self.clip_list.currentRowChanged.connect(self._switch)
        self.clip_list.itemClicked.connect(self._play_ending)
        box.addWidget(self.clip_list, 1)
        self.status = QLabel(objectName="hint", wordWrap=True)
        self.status.setContentsMargins(12, 0, 0, 0)
        box.addWidget(self.status)
        return side

    def _empty_page(self):
        page = QWidget()
        box = QVBoxLayout(page, spacing=8)
        self.empty_title = QLabel(objectName="title", alignment=Qt.AlignmentFlag.AlignCenter)
        self.empty_hint = QLabel(objectName="hint", alignment=Qt.AlignmentFlag.AlignCenter)
        box.addStretch()
        box.addWidget(self.empty_title)
        box.addWidget(self.empty_hint)
        box.addStretch()
        return page

    def _select_page(self):
        page = QWidget()
        main = QVBoxLayout(page, spacing=14)
        main.setContentsMargins(24, 18, 24, 24)

        self.title = QLabel(objectName="title")
        self.video_button = button("Watch video", self._show_video, "quiet")
        self.next_clip_button = button("Next clip", self._next_clip, tip="Arrow keys: next and previous clip")
        self.keep_button = button("Keep video", self._keep, "keep", "Moves the video back to Videos/Clips")
        self.delete_button = button("Delete", self._delete, "danger", "Del: moves the video to the trash")
        self.next_button = button("Continue", self._begin, "main", "Enter or Ctrl+S")
        self.next_button.setFixedWidth(130)
        header = QHBoxLayout(spacing=8)
        header.addWidget(self.title)
        header.addStretch()
        header.addWidget(self.video_button)
        header.addWidget(self.next_clip_button)
        header.addSpacing(12)
        header.addWidget(self.keep_button)
        header.addWidget(self.delete_button)
        header.addSpacing(12)
        header.addWidget(self.next_button)
        main.addLayout(header)

        self.track_buttons = TrackButtons(44)
        self.track_buttons.changed.connect(self._enable)
        self.timeline = Timeline()
        self.timeline.selected.connect(self._pick_range)
        self.timeline.seek.connect(self._click_wave)
        self.timeline.adjusted.connect(self._adjust_active)
        self.timeline.cut.connect(self._cut)
        self.timeline.restored.connect(self._restore)
        self.timeline.recut.connect(self._recut)
        self.timeline.painted.connect(self._switch_track)
        self.space_button = button("Play", self._space, tip="Space")
        self.space_button.setFixedWidth(104)
        self.guide = ElidedLabel(objectName="hint")
        self.tempo = QSlider(Qt.Orientation.Horizontal, minimum=4, maximum=12, singleStep=1, pageStep=4)
        self.tempo.setFixedWidth(100)
        self.tempo.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tempo.setToolTip("Only for listening through. A selected passage always plays at normal speed.")
        self.tempo_label = QLabel(objectName="hint")
        self.tempo_label.setFixedWidth(88)
        self.tempo.valueChanged.connect(self._tempo_changed)
        self.tempo.setValue(int(self.settings.value("tempo", 4)))
        self._tempo_changed(self.tempo.value())
        self.undo_button = button("Undo", lambda: self._undo(True), "quiet", "Ctrl+Z")
        self.redo_button = button("Redo", lambda: self._undo(False), "quiet", "Ctrl+Y")
        tools = [
            self.undo_button,
            self.redo_button,
            self.tempo_label,
            self.tempo,
            button("Last 30 s", lambda: self._zoom(False), "quiet"),
            button("Whole clip", lambda: self._zoom(True), "quiet"),
        ]
        main.addWidget(self._wave_card(self.track_buttons, self.timeline, self.space_button, self.guide, tools))

        self.selection = SelectionBar()
        self.selection.listened.connect(lambda: self._listen(self.session.passages[0]))
        self.selection.removed.connect(self._remove_passage)
        self.selection.match_clicked.connect(self._play_file)
        main.addWidget(self.selection)
        self.suggestions = SuggestionBar()
        self.suggestions.chosen.connect(self._pick_suggestion)
        self.suggestions.retried.connect(self._retry_suggestions)
        self.suggestions.load_wanted.connect(self._load_model)
        main.addWidget(self.suggestions)

        card = QFrame(objectName="card")
        inner = QVBoxLayout(card)
        inner.setContentsMargins(4, 6, 4, 6)
        self.transcript = Transcript()
        self.transcript.picked.connect(self._pick_words)
        self.transcript.seek.connect(self._click_wave)
        self.transcript.misheard.connect(self._ask_spelling)
        inner.addWidget(self.transcript)
        main.addWidget(card, 1)
        return page

    def _wave_card(self, tracks, timeline, play, guide, tools):
        card = QFrame(objectName="card")
        box = QVBoxLayout(card, spacing=8)
        box.setContentsMargins(10, 10, 10, 10)
        row = QHBoxLayout(spacing=10)
        row.addWidget(tracks, 0, Qt.AlignmentFlag.AlignTop)
        wave = QVBoxLayout(spacing=2)
        wave.addWidget(timeline)
        wave.addWidget(TimelineScroll(timeline))
        row.addLayout(wave, 1)
        box.addLayout(row)
        bar = QHBoxLayout(spacing=4)
        bar.addWidget(play)
        bar.addSpacing(10)
        bar.addWidget(guide, 1)
        for tool in tools:
            bar.addWidget(tool)
        box.addLayout(bar)
        return card

    def _edit_page(self):
        page = QWidget()
        box = QVBoxLayout(page, spacing=14)
        box.setContentsMargins(24, 18, 24, 24)
        self.back_button = button("Back", self._leave_edit)
        header = QHBoxLayout(spacing=14)
        header.addWidget(self.back_button)
        header.addWidget(QLabel("Edit clip", objectName="title"))
        header.addStretch()
        self.finish_button = button("Save and delete video", self._save_and_delete, "danger", "Ctrl+Shift+S")
        self.top_save_button = button("Save", self._save, "main", "Enter or Ctrl+S")
        self.top_save_button.setFixedWidth(130)
        header.addWidget(self.finish_button)
        header.addWidget(self.top_save_button)
        box.addLayout(header)

        self.edit_tracks = TrackButtons(56)
        self.edit_tracks.changed.connect(self._edit_enable)
        self.edit_timeline = Timeline(editing=True, row_height=56)
        self.edit_timeline.seek.connect(self._edit_seek)
        self.edit_timeline.adjusted.connect(self._adjust)
        self.edit_timeline.cut.connect(self._edit_cut)
        self.edit_timeline.restored.connect(self._edit_restore)
        self.edit_timeline.recut.connect(self._edit_recut)
        self.edit_timeline.painted.connect(self._edit_switch_track)
        self.play_button = button("Listen", self._play_result, tip="Space")
        self.play_button.setFixedWidth(104)
        self.fade = QSlider(Qt.Orientation.Horizontal, minimum=0, maximum=100, singleStep=5, pageStep=10)
        self.fade.setFixedWidth(120)
        self.fade.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fade.setToolTip("After a pause the fade gets shorter by itself, so that the first word stays loud")
        self.fade_label = QLabel(objectName="hint")
        self.fade_label.setFixedWidth(84)
        self.fade.valueChanged.connect(lambda value: self.fade_label.setText(f"Fade {value / 100:.2f} s"))
        self.fade.setValue(round(float(self.settings.value("fade", FADE_SECONDS)) * 100))
        self.fade.valueChanged.connect(self._fade_changed)
        self.edit_undo = button("Undo", lambda: self._undo(True), "quiet", "Ctrl+Z")
        self.edit_redo = button("Redo", lambda: self._undo(False), "quiet", "Ctrl+Y")
        self.edit_guide = ElidedLabel(ADJUST_GUIDE, objectName="hint")
        tools = [self.edit_undo, self.edit_redo, self.fade_label, self.fade]
        box.addWidget(self._wave_card(self.edit_tracks, self.edit_timeline, self.play_button, self.edit_guide, tools))

        card = QFrame(objectName="card")
        columns = QHBoxLayout(card, spacing=32)
        columns.setContentsMargins(20, 18, 20, 18)
        form = QVBoxLayout(spacing=8)
        target = QVBoxLayout(spacing=10)
        columns.addLayout(form, 2)
        columns.addLayout(target, 3)
        self.name = QLineEdit()
        self.folder_label = QLabel(objectName="section", textFormat=Qt.TextFormat.PlainText)
        self.folders = FolderPicker()
        self.folders.changed.connect(self._show_folder)
        self.folders.failed.connect(lambda message: QMessageBox.warning(self, "Clipper", message))
        self.trigger = QLineEdit(placeholderText="Leave empty, or for example: bist du slow, das ist asozial")
        holder = QWidget()
        inner = QVBoxLayout(holder)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.addWidget(self.folders)
        inner.addStretch(1)
        area = QScrollArea(widgetResizable=True)
        area.setWidget(holder)
        form.addWidget(QLabel("Name", objectName="section"))
        form.addWidget(self.name)
        form.addSpacing(10)
        form.addWidget(QLabel("Play automatically when someone says", objectName="section"))
        form.addWidget(self.trigger)
        form.addSpacing(14)
        self.ok_button = button("Save", self._save, "main", "Enter or Ctrl+S")
        self.ok_button.setFixedSize(220, 42)
        self.error = QLabel(objectName="error", wordWrap=True)
        save_row = QHBoxLayout(spacing=14)
        save_row.addWidget(self.ok_button)
        save_row.addWidget(QLabel("or Enter", objectName="hint"))
        save_row.addWidget(self.error, 1)
        form.addLayout(save_row)
        form.addSpacing(14)
        self.found = FoundClips(FOUND_CLIPS)
        self.found.clicked.connect(self._play_file)
        self.search_timer = QTimer(self, singleShot=True, interval=150)
        self.search_timer.timeout.connect(self._search)
        self.name.textChanged.connect(self.search_timer.start)
        form.addWidget(self.found)
        form.addStretch()
        self.nest_button = button("Create subfolder", self.folders.nest, "small")
        self.nest_button.setStyleSheet("min-height: 18px; max-height: 18px; border: none;")
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.folder_label, 1)
        folder_row.addWidget(self.nest_button)
        target.addLayout(folder_row)
        self.recent = RecentFolders()
        self.recent.chosen.connect(self.folders.select)
        target.addWidget(self.recent)
        target.addWidget(area, 1)
        box.addWidget(card, 1)
        self._show_folder()
        return page

    def _search(self):
        text = self.name.text()

        def done(found, _):
            if text == self.name.text():
                same = self.passage.same if self.passage else []
                paths = [*same, *(path for path in found or [] if path not in same)]
                self.found.show_paths(paths[:FOUND_CLIPS], same)

        self.jobs.run(lambda: library.search(text, FOUND_CLIPS), done)

    def _show_folder(self):
        path = " / ".join(self.folders.target.relative_to(library.ROOT).parts)
        self.folder_label.setText(f"Folder: {path}")
        self.nest_button.setVisible(self.folders.can_nest)

    def _describe(self, session):
        if session not in self.sessions:
            return
        i = self.sessions.index(session)
        title = " + ".join(clock(session, moment) for _, moment in session.clips)
        day = datetime.fromtimestamp(session.start + session.duration).date()
        age = (datetime.now().date() - day).days
        parts = [{0: "Today", 1: "Yesterday"}.get(age, f"{day:%d.%m.%Y}")]
        if any(job[0] is session for job in self.transcribing):
            parts.append("transcribing …")
        elif session.passages:
            parts.append("passage selected")
        elif session.suggestions:
            count = len(session.suggestions)
            parts.append(f"{count} suggestion{'s' if count > 1 else ''}")
        if session.saved:
            parts.append(f"{session.saved} saved")
        self.clip_list.describe(i, title, " · ".join(parts))
        if session is self.session:
            self.title.setText(title)

    # Queue

    def _scan(self):
        if QUEUE.is_dir():
            present = set(QUEUE.glob("*.mp4"))
            self.waiting = {path: span for path, span in self.waiting.items() if path in present}
            if not self.measuring and (fresh := present - self.seen):
                self.seen.update(fresh)
                self.measuring = True
                self.jobs.run(lambda: audio.time_spans(fresh), self._measured)
        if self.loading or self.measuring:
            return
        path = audio.next_to_load(self.waiting) if self.waiting else None
        if path and self._wanted(*self.waiting[path]):
            del self.waiting[path]
            self.loading = True
            sessions = list(self.sessions)
            self.jobs.run(lambda: self._load(path, sessions), lambda r, e: self._loaded(path, r, e))
            self._show_status()
            self._show_empty()
            return
        for session in self.sessions:
            if session.postponed:
                session.postponed = False
                self._transcribe_all(session)
        if not self.sessions:
            self._show_empty()

    def _measured(self, spans, _):
        self.measuring = False
        self.waiting.update(spans or {})
        self._scan()
        self._show_status()

    def _wanted(self, start, end):
        """New clips are always loaded, older ones only until the list on the left is full."""
        if not self.session:
            return not self.sessions
        if end > self.session.start or any(s.covers(start) for s in self.sessions):
            return True
        return len(self.sessions) - self.sessions.index(self.session) < self.clip_list.rows

    def _show_empty(self):
        busy = self.loading or self.measuring
        self.empty_title.setText("Loading clip …" if busy else "All done")
        self.empty_hint.setText("" if busy else "Press Ctrl+F8 to send the next clip here.")

    @staticmethod
    def _load(path, sessions):
        tracks, end = audio.decode(path), audio.end_time(path)
        session = next((s for s in sessions if s.overlaps(tracks, end)), None)
        return (session, session.extended(path, tracks, end)) if session else (audio.Session(path, tracks, end), None)

    def _loaded(self, path, result, error):
        self.loading = False
        if error:
            self._show_status()
            QMessageBox.warning(self, "Clipper", f"{path.name} cannot be opened and stays in the queue.")
            return
        session, extended = result
        since = 0.0
        if extended and session not in self.sessions:
            # The clip it belongs to was closed in the meantime.
            self.seen.discard(path)
            self._scan()
            return
        if extended:
            since = session.duration
            vars(session).update(extended)
        else:
            session.history = History(session)
            session.saved, session.postponed = 0, False
            self._add_session(session)
        if not session.words:
            cache.restore(session)
            since = 0.0
        self._describe(session)
        if session is self.session:
            self._show_session()
        later = [] if extended or session.words else cache.later_clips(path)
        session.postponed = any(clip.name in later for clip in self.waiting)
        if not session.postponed:
            self._transcribe_all(session, since)
        self._scan()
        self._show_status()

    def _transcribe_all(self, session, since=0.0):
        tracks = audio.heard(session.enabled) | set(session.words) | set(session.spoken_tracks)
        for track in sorted(tracks, key=lambda track: track not in session.enabled):
            if track not in session.words or since:
                self._transcribe(session, track, since)
        self._suggest_next()

    def _store(self, session):
        if session in self.sessions:
            cache.store(session, {track for other, track in self.transcribing if other is session})

    def _add_session(self, session):
        newer = sum(other.start > session.start for other in self.sessions)
        self.sessions.insert(newer, session)
        self.clip_list.insert(newer)

    # Selecting

    def _switch(self, i):
        if self.pages.currentIndex() == 1:
            self._leave_edit()
        self.player.stop()
        self._activate(None)
        self.position = self.timeline.playhead = None
        self.transcript.follow(None)
        self.session = self.sessions[i] if 0 <= i < len(self.sessions) else None
        self.pages.setCurrentIndex(0 if self.session else 2)
        if self.session:
            self._show_session()

    def _on_select_page(self, action):
        if self.pages.currentIndex() == 0 and self.session:
            action()

    def _next_clip(self, step=1):
        self.clip_list.setCurrentRow((self.clip_list.currentRow() + step) % self.clip_list.count())
        self._play_ending()

    def _play_ending(self):
        if self.session and self.position is None and not self.session.passages:
            self._play_from(max(0, self.session.duration - ENDING_SECONDS))

    def _show_session(self):
        end = self.session.duration
        view, old_end = self.timeline.view, self.timeline.limits[1]
        if self.timeline.session is not self.session or (view[1] >= old_end - 0.01 and not self.active):
            view = (end - VISIBLE_SECONDS, end)
        self.timeline.show_session(self.session, view)
        self.track_buttons.show_tracks(self.session, self.session.enabled)
        self.transcript.show_session(self.session)
        self._show_passages()
        self._show_suggestions()
        self._show_status()

    def _show_status(self):
        self.next_clip_button.setVisible(len(self.sessions) > 1)
        waiting = len(self.waiting) + self.loading
        self.status.setText(f"{waiting} more in the queue" if waiting and self.sessions else "")
        for session in self.sessions:
            self._describe(session)

    def _show_video(self):
        if not self.session:
            return
        clips = self.session.clips
        if len(clips) == 1:
            self._open_video(clips[0][0])
            return
        menu = QMenu(self)
        for path, moment in reversed(clips):
            menu.addAction(f"Clip {clock(self.session, moment)}", lambda path=path: self._open_video(path))
        menu.popup(self.video_button.mapToGlobal(self.video_button.rect().bottomLeft()))

    def _open_video(self, path):
        self.player.stop()
        # Started by niri, since a Qt player cannot run with the Qt variables from shell.nix.
        subprocess.Popen(["niri", "msg", "action", "spawn", "--", "xdg-open", str(path)])

    def _zoom(self, everything):
        if self.session:
            end = self.session.duration
            self.timeline.set_view(0 if everything else end - VISIBLE_SECONDS, end)

    @property
    def transcribing(self):
        return {*self.unwritten, *([self.writing] if self.writing else [])}

    def _transcribe(self, session, track, since=0.0):
        job = (session, track)
        self.unwritten[job] = min(since, self.unwritten.get(job, since))
        self._write_next()

    def _write_next(self):
        """One at a time, since each run loads its own copy of the model into VRAM."""
        if self.writing or not self.unwritten:
            return

        def turn(job):
            session, track = job
            return session is not self.session, self.sessions.index(session), track not in session.enabled

        job = min(self.unwritten, key=turn)
        session, track = self.writing = job
        since = self.unwritten.pop(job)

        def done(words, error):
            self.writing = None
            if error:
                session.suggestion_error = "the text is missing"
            else:
                session.words[track] = words
            self._write_next()
            self._suggest_next()
            self._store(session)
            if session is self.session and track in session.enabled:
                self.transcript.show_session(session)
            if session is self.session:
                if self.active and any(track in tracks for _, _, tracks in self.active.zones):
                    self.active.words = self._words_inside(self.active)
                    if self.pages.currentIndex() == 0:
                        self._show_selection(self.active)
            self._show_status()
            if error:
                self.status.setText(f"Transcription failed: {error}")

        self.jobs.run(lambda: session.transcribe(track, since), done)
        self._show_status()

    def _load_model(self):
        self.model_loading, self.model_error = True, ""
        self._show_suggestions()

        def done(_, error):
            self.model_loading, self.model_loaded = False, not error
            self.model_error = str(error or "")
            if self.session:
                self._show_suggestions()
            self._suggest_next()

        self.jobs.run(suggest.load, done)

    def _suggest_next(self):
        if self.suggesting or not self.model_loaded:
            return
        busy = {session for session, _ in self.transcribing}
        ready = [s for s in self.sessions if s not in busy and s.suggested_for < len(s.clips)]
        ready = [s for s in ready if all(track in s.words for track in s.spoken_tracks)]
        if not ready:
            return
        session = self.suggesting = min(ready, key=lambda s: s is not self.session)
        session.suggested_for = len(session.clips)

        def done(found, error):
            self.suggesting = None
            session.suggestions = [] if error else found
            session.suggestion_error = str(error or "")
            self._store(session)
            self._suggest_next()
            if session is self.session:
                self._show_suggestions()
            self._describe(session)

        self.jobs.run(lambda: suggest.find(session), done)

    def _show_suggestions(self):
        self.suggestions.show_suggestions(self.session.suggestions, self.session.suggestion_error)
        asked = self.session.suggested_for == len(self.session.clips)
        if not (asked or self.model_loaded or self.session.suggestion_error):
            self.suggestions.show_model(self.model_loading, self.model_error)
        self.transcript.suggestions = self.session.suggestions or []
        self.transcript.highlight()
        self.timeline.update()

    def _retry_suggestions(self):
        for session in self.sessions:
            if session.suggestion_error:
                session.suggestions, session.suggestion_error, session.suggested_for = None, "", 0
                for track in set(session.spoken_tracks) - set(session.words):
                    self._transcribe(session, track)
        self._show_suggestions()
        self._suggest_next()

    def _pick_suggestion(self, i):
        if i >= len(self.session.suggestions or []):
            return
        chosen = self.session.suggestions[i]
        enabled = self.session.enabled
        if 0 not in enabled and not chosen.tracks <= enabled:
            self._use_tracks(enabled | chosen.tracks)
        words = [w for track in audio.heard(self.session.enabled) for w in self.session.words.get(track, [])]
        words = [word for word in words if chosen.covers((word[1] + word[2]) / 2)]
        if words:
            self._pick_words(words)
        else:
            self._pick_range(chosen.start, chosen.end)
        margin = max(CONTEXT_SECONDS, (VISIBLE_SECONDS - chosen.end + chosen.start) / 2)
        self.timeline.set_view(chosen.start - margin, chosen.end + margin)

    def _enable(self, enabled):
        if enabled and self.session.passages:
            self.session.history.remember()
            self.session.passages[0].tracks = set(enabled)
            self.session.passages[0].zones = []
            self._show_history()
        self._use_tracks(enabled)
        if self.player.playing and self.position is not None:
            self._click_wave(self.position)

    def _use_tracks(self, enabled):
        self.session.enabled = set(enabled)
        self.track_buttons.show_tracks(self.session, enabled)
        self.timeline.update()
        self.transcript.show_session(self.session)
        for track in audio.heard(enabled):
            if track not in self.session.words and (self.session, track) not in self.transcribing:
                self._transcribe(self.session, track)

    def _pick_words(self, words):
        muted = self.session.muted_words(self.session.enabled)
        words = [word for word in words if word not in muted] or words
        start, end = min(w[1] for w in words), max(w[2] for w in words)
        others = [w for track in self.session.enabled for w in self.session.words.get(track, []) if w not in words]
        others = [w for w in others if w not in muted]
        before = max((w[2] for w in others if w[2] <= start), default=0.0)
        after = min((w[1] for w in others if w[1] >= end), default=self.session.duration)
        first, last = min(words, key=lambda w: w[1]), max(words, key=lambda w: w[2])
        edges = max(before, start - PADDING), min(after, end + PADDING)
        start, end = self.session.snap(*edges, self.session.enabled, first, last)
        self._add_passage(start, end, [w[0] for w in words])

    def _ask_spelling(self, heard):
        meant, wanted = QInputDialog.getText(self, "Clipper", f"Always replace “{heard}” with:", text=heard)
        meant = " ".join(meant.split())
        if wanted and meant and meant != heard:
            self._respell(heard, meant)

    def _respell(self, heard, meant):
        try:
            before = spelling.add(heard, meant)
        except (OSError, ValueError, AttributeError) as error:
            QMessageBox.warning(self, "Clipper", f"{spelling.FILE.name} was not changed: {error}")
            return
        rule = {heard.lower(): meant}
        changed = []
        for session in self.sessions:
            old = session.words
            session.words = {
                track: [(spelling.respell(text, rule), start, end) for text, start, end in words]
                for track, words in old.items()
            }
            changed.append((session, old, dict(session.words), [(p, p.words) for p in session.passages]))
            for passage in session.passages:
                passage.words = library.spoken_name([spelling.respell(" ".join(passage.words), rule)]).split()
        self._show_spelling()

        def undo():
            try:
                spelling.write(before)
            except OSError as error:
                QMessageBox.warning(self, "Clipper", f"{spelling.FILE.name} was not changed: {error}")
                return
            for session, old, new, passages in changed:
                # Tracks that were transcribed again in the meantime keep their new text.
                session.words.update({track: old[track] for track in old if session.words.get(track) is new[track]})
                for passage, words in passages:
                    passage.words = words
            self._show_spelling()

        self.toast.offer(f"“{heard}” is now always “{meant}”", undo)

    def _show_spelling(self):
        for session in self.sessions:
            self._store(session)
        if self.session:
            self.transcript.show_session(self.session)
        if self.active and self.pages.currentIndex() == 0:
            self._show_selection(self.active)

    def _pick_range(self, start, end):
        self._add_passage(start, end, self._words_between([(start, end)], self.session.enabled))

    def _add_passage(self, start, end, words):
        if not self.session.enabled:
            self.guide.setText("Turn on a track on the left first.")
            return
        passage = Passage(start, end, set(self.session.enabled), library.spoken_name(words).split())
        self.session.history.remember()
        self.session.passages = [passage]
        self._show_passages()
        self._listen(passage)
        self._find_same(passage)

    def _find_same(self, passage):
        sound = self.session.mix(passage.start, passage.end, passage.tracks)

        def done(found, _):
            passage.same.extend(found or [])
            if self.active is passage and self.pages.currentIndex() == 0:
                self._show_matches(passage)
            elif self.passage is passage and self.pages.currentIndex() == 1:
                self._search()

        self.jobs.run(lambda: sounds.same(sound), done)

    def _remove_passage(self):
        self.session.history.remember()
        self.session.passages = []
        self.player.stop()
        self._show_passages()

    def _show_passages(self):
        passages = self.session.passages
        self._activate(passages[0] if passages else None)
        self.next_button.setEnabled(bool(passages))
        if passages:
            self._show_selection(passages[0])
        else:
            self.wanted = None
            self.selection.show_passage(None)
        self._show_history()
        self._describe(self.session)
        self.transcript.passages = passages
        self.transcript.highlight()
        self.timeline.update()

    def _show_selection(self, passage):
        title = " ".join(passage.words)
        self.selection.show_passage(title, f"{passage.length:.1f} s")
        self.wanted = title
        if title == self.matches[0]:
            self._show_matches(passage)
            return

        def done(found, _):
            if self.wanted == title:
                self.matches = (title, found or [])
                self._show_matches(passage)

        self.jobs.run(lambda: library.similar(title.split()), done)

    def _show_matches(self, passage):
        named = self.matches[1] if self.matches[0] == self.wanted else []
        same = [(None, path) for path in passage.same]
        self.selection.show_matches([*same, *(match for match in named if match[1] not in passage.same)][:3])

    def _play_file(self, path):
        try:
            sound = audio.load(path)
        except subprocess.CalledProcessError:
            self.status.setText(f"{path.name} cannot be played")
            return
        self.free = False
        self.player.play(sound, [])
        self.space_button.setText("Pause")
        self.play_button.setText("Stop")

    def _play_passage(self, passage, start=0):
        self._play_raw(max(start, passage.start), passage.end, passage.tracks, passage.cuts, passage.zones)

    def _play_raw(self, start, end, tracks, cuts=(), zones=(), speed=1):
        sound = audio.limit(self.session.mix(start, end, tracks, cuts, zones), 1)
        self.free = False
        self.player.play(sound, audio.kept(start, end, cuts), speed)

    def _tempo_changed(self, value):
        self.tempo_label.setText(f"Speed {value / 4:g}×")
        self.settings.setValue("tempo", value)
        if self.player.playing and self.free:
            self.tempo_timer.start()

    def _apply_tempo(self):
        if self.player.playing and self.free and self.pages.currentIndex() == 0:
            self._play_from(self.position)

    def _activate(self, passage):
        self.active = passage
        self.timeline.passage = passage
        self.timeline.adjustable = passage is not None
        self.timeline.range = (passage.start, passage.end) if passage else None
        self.timeline.update()
        self._show_active()

    def _show_active(self):
        self.guide.setText(adjust_guide(self.active) if self.active else PICK_GUIDE)

    def _show_history(self):
        history = self.session.history
        for undo, redo in ((self.undo_button, self.redo_button), (self.edit_undo, self.edit_redo)):
            undo.setEnabled(len(history.past) > history.floor)
            redo.setEnabled(bool(history.future))

    def _listen(self, passage):
        self._activate(passage)
        margin = min(CONTEXT_SECONDS, max(1, (passage.end - passage.start) * 0.3))
        self.timeline.set_view(passage.start - margin, passage.end + margin)
        self._play_passage(passage)

    def _words_inside(self, passage):
        words = []
        for part in audio.kept(passage.start, passage.end, passage.cuts):
            for start, end, tracks in audio.spans(*part, passage.tracks, passage.zones):
                words += self._words_between([(start, end)], tracks)
        return library.spoken_name(words).split()

    def _words_between(self, parts, tracks):
        muted = self.session.muted_words(tracks)
        words = [word for _, _, line in to_lines(self.session, tracks) for word in line if word not in muted]
        return [text for text, start, end in words if any(a <= (start + end) / 2 <= b for a, b in parts)]

    def _adjust_active(self, start, end):
        def move(passage):
            passage.start, passage.end = start, end

        self._change([self.active], move, self._after_drag(self.active, start, end))

    def _after_drag(self, passage, start, end):
        """After moving the end of a long passage, only its ending is worth hearing again."""
        return end - TAIL_SECONDS if start == passage.start and end - start > TAIL_SECONDS + 0.5 else start

    def _change(self, passages, action, listen_from=None, changed_at=None):
        self.session.history.remember()
        for passage in passages:
            before = self._words_inside(passage)
            action(passage)
            after = self._words_inside(passage)
            if after != before:
                passage.words = after
        self._show_passages()
        chosen = passages[0]
        if chosen is self.active:
            self._activate(chosen)
            if not self._play_on(chosen, changed_at):
                self._play_passage(chosen, listen_from or 0)
        else:
            self._listen(chosen)

    def _untouched(self, passage, changed_at):
        """What the player has already taken, if it plays the passage and has not come to the change yet."""
        ahead = None if self.free or changed_at is None else self.player.ahead()
        return ahead if ahead and passage.start <= ahead[1] < changed_at - SPLICE_SECONDS else None

    def _play_on(self, passage, changed_at):
        ahead = self._untouched(passage, changed_at)
        if not ahead:
            return False
        fed, moment = ahead
        sound = audio.limit(self.session.mix(moment, passage.end, passage.tracks, passage.cuts, passage.zones), 1)
        return self.player.splice(sound, audio.kept(moment, passage.end, passage.cuts), fed)

    def _cut(self, start, end):
        candidates = [self.active] if self.active else self.session.passages
        touched = [p for p in candidates if p.start < end and start < p.end]
        if touched:
            self._change(touched, lambda p: p.cut(start, end), changed_at=start)
        else:
            self.guide.setText("Select a passage first to cut something out.")

    def _restore(self, regions):
        if self.active:
            self._change([self.active], lambda p: p.restore(regions), changed_at=min(regions)[0])

    def _track_switch(self, track, regions, on):
        combined = self.session.names is audio.TRACK_NAMES

        def switch(passage):
            for start, end in regions:
                passage.switch(track, start, end, on, combined)

        return switch

    def _switch_track(self, track, regions, on):
        start = min(regions)[0]
        self._change([self.active], self._track_switch(track, regions, on), start - 1, start)
        for _, _, tracks in self.active.zones:
            for missing in audio.heard(tracks) - set(self.session.words):
                self._transcribe(self.session, missing)

    def _recut(self, old, new):
        self._change([self.active], lambda p: p.recut(old, new), new[0] - 1, min(old[0], new[0]))

    def _undo(self, back):
        focused = self.focusWidget()
        if isinstance(focused, QLineEdit):
            focused.undo() if back else focused.redo()
            return
        if self.toast.isVisible() and not (self.session and self.session.history.past) and back:
            self.toast.undo_button.click()
            return
        if not self.session or self.saving or not self.session.history.step(back):
            return
        self.player.stop()
        if self.pages.currentIndex() == 1:
            self._show_edges()
            self._changed()
        else:
            self._show_passages()
            self._follow_passage()

    def _follow_passage(self):
        if self.session.passages and self.session.passages[0].tracks != self.session.enabled:
            self._use_tracks(self.session.passages[0].tracks)

    def _click_wave(self, moment):
        chosen = self.active
        if chosen and chosen.start <= moment < chosen.end:
            self._play_passage(chosen, moment)
        else:
            self._play_from(moment)

    def _play_from(self, moment):
        self._show_moment(moment)
        self._play_raw(moment, self.session.duration, self.session.enabled, speed=self.tempo.value() / 4)
        self.free = True

    def _show_moment(self, moment):
        start, end = self.timeline.view
        if not start <= moment < end:
            begin = moment - (end - start) * 0.1
            self.timeline.set_view(begin, begin + end - start)

    def _playhead(self, moment):
        editing = self.pages.currentIndex() == 1
        timeline = self.edit_timeline if editing else self.timeline
        # Follows playback past the edge, but leaves the view alone after the user scrolled elsewhere.
        before, (start, end) = timeline.playhead, timeline.view
        if not editing and None not in (moment, before) and start <= before < end <= moment:
            self._show_moment(moment)
        if not editing and moment is None:
            # Stays where Space continues.
            moment = self.position
        timeline.move_playhead(moment)
        if not editing:
            self.position = moment
            self.transcript.follow(moment)
        self.play_button.setText("Stop" if self.player.playing else "Listen")
        self.space_button.setText("Pause" if self.player.playing else "Play")

    def _space(self):
        if self.player.playing:
            self.player.stop()
        elif self.pages.currentIndex() == 1:
            self._play_result()
        elif self.active:
            passage, paused = self.active, self.position is not None
            resume = paused and passage.start <= self.position < passage.end - 0.15
            self._play_passage(passage, self.position if resume else 0)
        elif self.session:
            finished = self.position is None or self.position > self.session.duration - 0.1
            self._play_from(self.timeline.view[0] if finished else self.position)

    def _confirm(self):
        page = self.pages.currentIndex()
        if page == 0:
            self.next_button.click()
        elif page == 1 and self.sound is None and not self.error.text():
            self.confirmed = True
        elif page == 1:
            self.ok_button.click()

    def _escape(self):
        self.player.stop()

    # Editing

    def _begin(self):
        self.player.stop()
        self.queue_timer.stop()
        self.passage = passage = self.session.passages[0]
        self.pages.setCurrentIndex(1)
        limits = (max(0, passage.start - CONTEXT_SECONDS), min(self.session.duration, passage.end + CONTEXT_SECONDS))
        self.edit_timeline.show_session(self.session, limits, limits)
        self.session.history.floor = len(self.session.history.past)
        self.session.history.future.clear()
        self._show_edges()
        self.edit_timeline.setFocus()
        self.confirmed, self.resume_at, self.changed_at = False, None, None
        self.name.setText(" ".join(passage.words))
        self.name.setCursorPosition(0)
        self.trigger.clear()
        self.folders.reset()
        self.recent.refresh()
        self._render()

    def _can_save(self, ready):
        for save in (self.ok_button, self.top_save_button, self.finish_button):
            save.setEnabled(ready)

    def _show_edges(self):
        passage = self.passage
        self.edit_timeline.passage = passage
        self.edit_timeline.enabled = passage.tracks
        self.edit_timeline.range = (passage.start, passage.end)
        self.edit_timeline.cuts = passage.cuts
        self.edit_guide.setText(adjust_guide(passage))
        self._show_fades()
        self.edit_tracks.show_tracks(self.session, passage.tracks)
        self._show_history()

    def _show_fades(self):
        passage, timeline = self.passage, self.edit_timeline
        parts = audio.kept(passage.start, passage.end, passage.cuts)
        sound = self.session.mix(passage.start, passage.end, passage.tracks, passage.cuts, passage.zones)
        fade_in, fade_out = audio.fades(sound, self.fade.value() / 100)
        timeline.faded = timeline.range
        timeline.fades = []
        if parts and fade_in and fade_out:
            # A fade ends at the next cut on screen, even if it goes on behind it.
            timeline.fades = [
                (parts[0][0], min(parts[0][0] + fade_in, parts[0][1])),
                (parts[-1][1], max(parts[-1][1] - fade_out, parts[-1][0])),
            ]
        timeline.update()

    def _leave_edit(self):
        self.session.history.floor = 0
        self.player.stop()
        self.render_timer.stop()
        self.render_id += 1
        self.pages.setCurrentIndex(0)
        self._show_session()
        self._follow_passage()
        self.queue_timer.start()

    def _edit_enable(self, tracks):
        def change(passage):
            passage.tracks, passage.zones = tracks, []

        self._edit(change)

    def _edit(self, action, changed_at=None):
        self.session.history.remember()
        action(self.passage)
        self._show_edges()
        self._changed(changed_at)

    def _edit_cut(self, start, end):
        self._edit(lambda passage: passage.cut(start, end), start)

    def _edit_restore(self, cuts):
        self._edit(lambda passage: passage.restore(cuts), min(cuts)[0])

    def _edit_switch_track(self, track, regions, on):
        start = min(regions)[0]
        self.resume_at = max(self.passage.start, start - 1)
        self._edit(self._track_switch(track, regions, on), start)

    def _edit_recut(self, old, new):
        self.resume_at = max(self.passage.start, new[0] - 1)
        self._edit(lambda passage: passage.recut(old, new), min(old[0], new[0]))

    def _adjust(self, start, end):
        def move(passage):
            passage.start, passage.end = start, end

        self.resume_at = self._after_drag(self.passage, start, end)
        self._edit(move)

    def _fade_changed(self, value):
        self.settings.setValue("fade", value / 100)
        if self.pages.currentIndex() == 1:
            self._show_fades()
        self._changed()

    def _changed(self, changed_at=None):
        self.confirmed = False
        if self._untouched(self.passage, changed_at):
            self.changed_at = min(changed_at, self.changed_at or changed_at)
        else:
            self.changed_at = None
            self.player.stop()
        self.render_id += 1
        self.sound = None
        self._can_save(False)
        self.play_button.setEnabled(False)
        self.render_timer.start()

    def _render(self):
        self.render_id += 1
        current, passage = self.render_id, self.passage
        self.sound = None
        self._can_save(False)
        self.play_button.setEnabled(False)
        self.error.clear()
        start, end, tracks, cuts = passage.start, passage.end, set(passage.tracks), list(passage.cuts)
        session, fade, zones = self.session, self.fade.value() / 100, list(passage.zones)

        def done(sound, error):
            if current != self.render_id:
                return
            changed_at, self.changed_at = self.changed_at, None
            if error:
                self.player.stop()
                self.confirmed = False
                self.error.setText(str(error))
                return
            self.sound = sound
            self._can_save(True)
            self.play_button.setEnabled(True)
            self.parts = audio.kept(start, end, cuts)
            resume_at, self.resume_at = self.resume_at, None
            if self.confirmed:
                self.confirmed = False
                self._save()
            elif ahead := self._untouched(passage, changed_at):
                self._play_rendered(ahead[1], ahead[0])
            elif resume_at or changed_at:
                self._edit_seek(resume_at or max(start, changed_at - 1))
            else:
                self._play_rendered(start)

        self.jobs.run(lambda: audio.render(session.mix(start, end, tracks, cuts, zones), fade), done)

    def _play_result(self):
        if self.player.playing:
            self.player.stop()
        elif self.sound is not None:
            self._play_rendered(self.passage.start)

    def _play_rendered(self, moment, fed=None):
        parts = audio.after(self.parts, moment)
        length = sum(end - start for start, end in parts)
        if not parts:
            return
        sound = self.sound[-round(length * audio.RATE) :]
        if fed is None or not self.player.splice(sound, parts, fed):
            self.free = False
            self.player.play(sound, parts)

    def _edit_seek(self, moment):
        passage = self.passage
        if not passage.start <= moment < passage.end:
            self._play_raw(moment, self.edit_timeline.limits[1], passage.tracks)
            self.free = True
        elif self.sound is not None:
            self._play_rendered(moment)

    def _save_and_delete(self):
        self._save(then=self._delete)

    def _save(self, then=None):
        if not self.folders.finish():
            return
        self.player.stop()
        sound, passage = self.sound, self.passage
        folder, name = self.folders.target, self.name.text()
        phrases = library.to_phrases(self.trigger.text())
        self._lock(True)

        def done(_, error):
            self._lock(False)
            if error:
                self.error.setText(str(error))
                return
            self.session.saved += 1
            middle = (passage.start + passage.end) / 2
            if self.session.suggestions:
                self.session.suggestions = [s for s in self.session.suggestions if not s.covers(middle)]
            self._store(self.session)
            self.session.passages = []
            self.matches = (None, [])
            self.session.history.clear()
            self._leave_edit()
            self._resume_after(passage)
            if then:
                then()

        self.jobs.run(lambda: library.save(sound, folder, name, phrases), done)

    def _resume_after(self, passage):
        words = [w for track in self.session.enabled for w in self.session.words.get(track, [])]
        following = (w[1] - 0.01 for w in words if (w[1] + w[2]) / 2 > passage.end)
        self.position = min(following, default=passage.end)
        self.position = min(self.position, passage.end)
        self.timeline.playhead = self.position
        self.timeline.set_view(self.position - VISIBLE_SECONDS / 3, self.position + VISIBLE_SECONDS * 2 / 3)
        self.transcript.follow(self.position)

    def _lock(self, locked):
        self.saving = locked
        self.pages.widget(1).setEnabled(not locked)
        self.clip_list.setEnabled(not locked)

    # Finishing

    def _keep(self):
        session, moved = self.session, []
        for path, _ in session.clips:
            original, target = CLIPS / path.name, CLIPS / f"{path.stem.removesuffix(audio.KEPT)}{audio.KEPT}.mp4"
            if target.exists():
                QMessageBox.warning(self, "Clipper", f"{target} already exists, the video stays in {QUEUE}.")
            elif path.exists():
                if original.exists() and original.samefile(path):
                    original.unlink()
                path.rename(target)
                moved.append((target, path))
        if moved:
            self.toast.offer("Keep video", lambda: self._undelete(session, moved))
        self._close_session()

    def _delete(self):
        session, trashed = self.session, []
        for path, _ in session.clips:
            file = QFile(path)
            original = CLIPS / path.name
            if original.exists() and path.exists() and original.samefile(path):
                linked = QFile(original)
                if linked.moveToTrash():
                    trashed.append((Path(linked.fileName()), original))
            if path.exists() and not file.moveToTrash():
                self._untrash(trashed)
                QMessageBox.warning(self, "Clipper", f"{path.name} could not be moved to the trash.")
                return
            trashed.append((Path(file.fileName()), path))
        self.toast.offer("Video deleted" if len(session.clips) == 1 else "Videos deleted", lambda: self._undelete(session, trashed))
        self._close_session()

    def _untrash(self, trashed):
        for current, original in trashed:
            if current != original and current.exists() and not original.exists():
                current.rename(original)
                (current.parent.parent / "info" / f"{current.name}.trashinfo").unlink(missing_ok=True)

    def _undelete(self, session, trashed):
        if self.saving:
            self.toast.offer("Still saving", lambda: self._undelete(session, trashed))
            return
        self.seen.update(path for path, _ in session.clips)
        self._untrash(trashed)
        self._add_session(session)
        self.clip_list.setCurrentRow(self.sessions.index(session))
        self.unwritten.update(session.unwritten)
        self._write_next()
        self._suggest_next()
        self._store(session)
        self._show_status()

    def _close_session(self):
        self.player.stop()
        i = self.sessions.index(self.session)
        session = self.sessions.pop(i)
        cache.forget(session)
        session.unwritten = {job: self.unwritten.pop(job) for job in list(self.unwritten) if job[0] is session}
        self.seen.difference_update(path for path, _ in session.clips)
        self.clip_list.blockSignals(True)
        self.clip_list.takeItem(i)
        self.clip_list.blockSignals(False)
        self._switch(self.clip_list.currentRow())
        self._show_empty()
        self._play_ending()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.toast.place()

    def closeEvent(self, event):
        self.player.stop()
        if self.model_loaded or self.model_loading:
            with contextlib.suppress(RuntimeError):
                suggest.unload()
        event.accept()


def main():
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    app = QApplication(sys.argv)
    app.setApplicationName("clipper")
    app.setDesktopFileName("clipper")
    style.apply(app)
    window = Window()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

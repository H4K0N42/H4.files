import filecmp
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QFile, QObject, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import audio
import library
import style
from controls import ClipList, FolderPicker, PassageCard, TrackButtons, button
from corrections import Corrections
from widgets import Timeline, Transcript, clock, to_lines

CLIPS = Path.home() / "Videos/Clips"
QUEUE = Path(os.environ.get("CLIPPER_QUEUE") or Path.home() / "Videos/Clips_Queue")
VISIBLE_SECONDS = 30
CONTEXT_SECONDS = 5
FADE_SECONDS = 0.5
PADDING = 0.15
PICK_GUIDE = "Text markieren, um eine Stelle auszuwählen. Wort anklicken, um ab dort zu hören."
ADJUST_GUIDE = "Klicken versetzt Anfang oder Ende. Mit rechts ziehen schneidet etwas raus."
CUT_GUIDE = "Nochmal mit rechts über Rot ziehen holt es zurück."


@dataclass
class Passage:
    start: float
    end: float
    tracks: set
    words: list
    cuts: list = field(default_factory=list)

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

    def restore(self, cuts):
        self.cuts = [cut for cut in self.cuts if cut not in cuts]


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


class Player(QObject):
    moved = Signal(object)

    def __init__(self):
        super().__init__()
        self.process = None
        self.file = None
        self.timer = QTimer(self, interval=30)
        self.timer.timeout.connect(self._tick)

    def play(self, sound, parts):
        self.stop()
        if not len(sound):
            return
        self.file = tempfile.NamedTemporaryFile(prefix="clipper-")
        self.file.write(sound.tobytes())
        self.file.flush()
        command = ["pw-cat", "--playback", "--raw", "--rate", str(audio.RATE), "--channels", "2", "--format", "f32"]
        self.process = subprocess.Popen([*command, self.file.name], stderr=subprocess.DEVNULL)
        self.parts, self.began = parts, time.monotonic()
        self.timer.start()

    @property
    def playing(self):
        return self.process is not None

    def stop(self):
        if self.process:
            self.process.kill()
            self.process.wait()
            self.process = None
            self.file.close()
            self.timer.stop()
            self.moved.emit(None)

    def _tick(self):
        if self.process.poll() is not None:
            self.stop()
        else:
            passed = time.monotonic() - self.began
            for start, end in self.parts:
                if passed <= end - start:
                    break
                passed -= end - start
            self.moved.emit(min(start + passed, end))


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
        self.transcribing = set()
        self.rerun = {}
        self.index = 0
        self.sound = None
        self.render_id = 0
        self.corrections = Corrections()
        self.saving = False
        self.parts = []
        self.cards = []

        self.setObjectName("window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._build()
        self.player.moved.connect(self._playhead)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, self._space)
        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, self._escape)
        QShortcut(QKeySequence("Ctrl+Return"), self, self._confirm)
        QShortcut(QKeySequence("Ctrl+Z"), self, lambda: self._undo(True))
        QShortcut(QKeySequence("Ctrl+Y"), self, lambda: self._undo(False))
        QShortcut(QKeySequence("Ctrl+Shift+Z"), self, lambda: self._undo(False))

        self.render_timer = QTimer(self, singleShot=True, interval=300)
        self.render_timer.timeout.connect(self._render)
        self.queue_timer = QTimer(self, interval=1000)
        self.queue_timer.timeout.connect(self._scan)
        self.queue_timer.start()
        self._scan()

    def _build(self):
        self.pages = QStackedWidget()
        self.pages.addWidget(self._select_page())
        self.pages.addWidget(self._edit_page())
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
        box.addWidget(self.clip_list, 1)
        self.status = QLabel("Clip wird geladen …", objectName="hint", wordWrap=True)
        self.status.setContentsMargins(12, 0, 0, 0)
        box.addWidget(self.status)
        return side

    def _select_page(self):
        page = QWidget()
        columns = QHBoxLayout(page, spacing=0)
        columns.setContentsMargins(0, 0, 0, 0)
        main = QVBoxLayout(spacing=14)
        main.setContentsMargins(24, 18, 24, 24)
        columns.addLayout(main, 1)
        columns.addWidget(self._passage_panel())

        self.title = QLabel(objectName="title")
        self.video_button = button("Video ansehen", self._show_video, "quiet")
        self.next_clip_button = button("Nächster Clip", self._next_clip)
        header = QHBoxLayout()
        header.addWidget(self.title)
        header.addStretch()
        header.addWidget(self.video_button)
        header.addWidget(self.next_clip_button)
        main.addLayout(header)

        self.track_buttons = TrackButtons(44)
        self.track_buttons.changed.connect(self._enable)
        self.timeline = Timeline()
        self.timeline.selected.connect(self._pick_range)
        self.timeline.seek.connect(self._seek)
        self.timeline.adjusted.connect(self._adjust_active)
        self.timeline.cut.connect(self._cut)
        self.timeline.restored.connect(self._restore)
        self.space_button = button("Abspielen", self._space, tip="Leertaste")
        self.space_button.setFixedWidth(104)
        self.guide = QLabel(objectName="hint")
        self.undo_button = button("Rückgängig", lambda: self._undo(True), "quiet", "Strg+Z")
        self.redo_button = button("Wiederholen", lambda: self._undo(False), "quiet", "Strg+Y")
        tools = [
            self.undo_button,
            self.redo_button,
            button("Letzte 30 s", lambda: self._zoom(False), "quiet"),
            button("Ganzer Clip", lambda: self._zoom(True), "quiet"),
        ]
        main.addWidget(self._wave_card(self.track_buttons, self.timeline, self.space_button, self.guide, tools))

        card = QFrame(objectName="card")
        inner = QVBoxLayout(card)
        inner.setContentsMargins(4, 6, 4, 6)
        self.transcript = Transcript()
        self.transcript.picked.connect(self._pick_words)
        self.transcript.seek.connect(self._seek)
        inner.addWidget(self.transcript)
        main.addWidget(card, 1)
        return page

    def _wave_card(self, tracks, timeline, play, guide, tools):
        card = QFrame(objectName="card")
        box = QVBoxLayout(card, spacing=8)
        box.setContentsMargins(10, 10, 10, 10)
        row = QHBoxLayout(spacing=10)
        row.addWidget(tracks)
        row.addWidget(timeline, 1)
        box.addLayout(row)
        bar = QHBoxLayout(spacing=4)
        bar.addWidget(play)
        bar.addSpacing(10)
        guide.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bar.addWidget(guide, 1)
        for tool in tools:
            bar.addWidget(tool)
        box.addLayout(bar)
        return card

    def _passage_panel(self):
        side = QFrame(objectName="right")
        side.setFixedWidth(340)
        box = QVBoxLayout(side, spacing=12)
        box.setContentsMargins(20, 24, 20, 24)
        self.passage_title = QLabel("Deine Stellen", objectName="section")
        box.addWidget(self.passage_title)
        self.passage_box = QVBoxLayout(spacing=8)
        self.passage_box.setContentsMargins(0, 0, 0, 0)
        holder = QWidget()
        holder.setLayout(self.passage_box)
        area = QScrollArea(widgetResizable=True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setWidget(holder)
        box.addWidget(area, 1)
        self.next_button = button("Weiter", self._begin, "main", "Strg+Enter")
        self.next_button.setFixedHeight(42)
        box.addWidget(self.next_button)
        box.addSpacing(10)
        box.addWidget(QLabel("Fertig mit diesem Clip?", objectName="section"))
        self.keep_button = button("Video behalten", self._keep, tip="Verschiebt das Video zurück nach Videos/Clips")
        self.delete_button = button("Löschen", self._delete, tip="Verschiebt das Video in den Papierkorb")
        row = QHBoxLayout(spacing=8)
        row.addWidget(self.keep_button, 1)
        row.addWidget(self.delete_button, 1)
        box.addLayout(row)
        return side

    def _edit_page(self):
        page = QWidget()
        box = QVBoxLayout(page, spacing=14)
        box.setContentsMargins(24, 18, 24, 24)
        self.back_button = button("Zurück", self._leave_edit)
        self.progress = QLabel(objectName="title")
        header = QHBoxLayout(spacing=14)
        header.addWidget(self.back_button)
        header.addWidget(self.progress)
        header.addStretch()
        box.addLayout(header)

        self.edit_tracks = TrackButtons(56)
        self.edit_tracks.changed.connect(self._edit_enable)
        self.edit_timeline = Timeline(editing=True, row_height=56)
        self.edit_timeline.adjusted.connect(self._adjust)
        self.edit_timeline.cut.connect(self._edit_cut)
        self.edit_timeline.restored.connect(self._edit_restore)
        self.play_button = button("Anhören", self._play_result, tip="Leertaste")
        self.play_button.setFixedWidth(104)
        self.fade = QSlider(Qt.Orientation.Horizontal, minimum=0, maximum=100, singleStep=5, pageStep=10)
        self.fade.setFixedWidth(120)
        self.fade.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fade.setToolTip("Nach einer Pause wird der Fade automatisch kürzer, damit das erste Wort laut bleibt")
        self.fade_label = QLabel(objectName="hint")
        self.fade_label.setFixedWidth(84)
        self.fade.valueChanged.connect(lambda value: self.fade_label.setText(f"Fade {value / 100:.2f} s".replace(".", ",")))
        self.fade.setValue(round(float(self.settings.value("fade", FADE_SECONDS)) * 100))
        self.fade.valueChanged.connect(self._fade_changed)
        self.edit_undo = button("Rückgängig", lambda: self._undo(True), "quiet", "Strg+Z")
        self.edit_redo = button("Wiederholen", lambda: self._undo(False), "quiet", "Strg+Y")
        self.edit_guide = QLabel(ADJUST_GUIDE, objectName="hint")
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
        self.learned = QLabel(objectName="hint", wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.folder_label = QLabel(objectName="section", textFormat=Qt.TextFormat.PlainText)
        self.folders = FolderPicker()
        self.folders.changed.connect(self._show_folder)
        self.folders.failed.connect(lambda message: QMessageBox.warning(self, "Clipper", message))
        self._show_folder()
        self.trigger = QLineEdit(placeholderText="Leer lassen, oder zum Beispiel: bist du slow, bist du slov")
        holder = QWidget()
        inner = QVBoxLayout(holder)
        inner.setContentsMargins(0, 0, 0, 0)
        inner.addWidget(self.folders)
        inner.addStretch(1)
        area = QScrollArea(widgetResizable=True)
        area.setWidget(holder)
        form.addWidget(QLabel("Name", objectName="section"))
        form.addWidget(self.name)
        form.addWidget(self.learned)
        form.addSpacing(10)
        form.addWidget(QLabel("Automatisch abspielen, wenn jemand sagt", objectName="section"))
        form.addWidget(self.trigger)
        form.addStretch()
        target.addWidget(self.folder_label)
        target.addWidget(area, 1)
        box.addWidget(card, 1)

        self.error = QLabel(objectName="error", wordWrap=True)
        self.skip_button = button("Überspringen", self._skip, "quiet")
        self.ok_button = button("Speichern", self._save, "main", "Strg+Enter")
        self.ok_button.setFixedHeight(42)
        self.ok_button.setMinimumWidth(240)
        bottom = QHBoxLayout(spacing=8)
        bottom.addWidget(self.error, 1)
        bottom.addWidget(self.skip_button)
        bottom.addWidget(self.ok_button)
        box.addLayout(bottom)
        return page

    def _show_folder(self):
        path = " / ".join(self.folders.target.relative_to(library.ROOT).parts)
        self.folder_label.setText(f"Ordner: {path}")

    def _describe(self, session):
        if session not in self.sessions:
            return
        i = self.sessions.index(session)
        title = " + ".join(clock(session, moment) for _, moment in session.clips)
        day = datetime.fromtimestamp(session.start + session.duration).date()
        age = (datetime.now().date() - day).days
        parts = [{0: "Heute", 1: "Gestern"}.get(age, f"{day:%d.%m.%Y}")]
        if any(job[0] is session for job in self.transcribing):
            parts.append("erkenne Text …")
        elif session.passages:
            count = len(session.passages)
            parts.append("1 Stelle" if count == 1 else f"{count} Stellen")
        if session.saved:
            parts.append(f"{session.saved} gespeichert")
        self.clip_list.describe(i, title, " · ".join(parts))
        if session is self.session:
            self.title.setText(title)

    # Queue

    def _scan(self):
        if QUEUE.is_dir():
            fresh = [path for path in QUEUE.glob("*.mp4") if path not in self.seen]
            self.seen.update(fresh)
            self.waiting.update({path: audio.time_span(path) for path in fresh})
        if not self.loading and self.waiting:
            path = audio.next_to_load(self.waiting)
            del self.waiting[path]
            self.loading = True
            self._show_status()
            self.jobs.run(lambda: (audio.decode(path), audio.end_time(path)), lambda r, e: self._loaded(path, r, e))
        elif not self.loading and not self.sessions:
            self.status.setText("Keine Clips in der Warteschlange")

    def _loaded(self, path, result, error):
        self.loading = False
        if error:
            self._show_status()
            QMessageBox.warning(self, "Clipper", f"{path.name} lässt sich nicht öffnen und bleibt liegen.")
            return
        tracks, end = result
        session = next((s for s in self.sessions if s.overlaps(tracks, end)), None)
        since = 0.0
        if session:
            since = session.append(path, tracks, end)
        else:
            session = audio.Session(path, tracks, end)
            session.history = History(session)
            session.saved = 0
            newer = sum(other.start > session.start for other in self.sessions)
            self.sessions.insert(newer, session)
            self.clip_list.insert(newer)
        self._describe(session)
        if session is self.session:
            self._show_session()
        for track in session.enabled | set(session.words):
            self._transcribe(session, track, since)
        self._scan()

    # Selecting

    def _switch(self, i):
        if self.pages.currentIndex() == 1:
            self._leave_edit()
        self.player.stop()
        self._activate(None)
        self.position = self.timeline.playhead = None
        self.transcript.follow(None)
        self.session = self.sessions[i] if 0 <= i < len(self.sessions) else None
        if self.session:
            self._show_session()

    def _next_clip(self):
        self.clip_list.setCurrentRow((self.clip_list.currentRow() + 1) % self.clip_list.count())

    def _show_session(self):
        end = self.session.duration
        view, old_end = self.timeline.view, self.timeline.limits[1]
        if self.timeline.session is not self.session or (view[1] >= old_end - 0.01 and not self.active):
            view = (end - VISIBLE_SECONDS, end)
        self.timeline.show_session(self.session, view)
        self._activate(self.active if any(p is self.active for p in self.session.passages) else None)
        self.track_buttons.show_tracks(self.session, self.session.enabled)
        self.transcript.show_session(self.session)
        self._show_passages()
        self._show_status()

    def _show_status(self):
        self.next_clip_button.setVisible(len(self.sessions) > 1)
        self.status.setText("Clip wird geladen …" if self.loading else "")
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
            self._activate(None)
            end = self.session.duration
            self.timeline.set_view(0 if everything else end - VISIBLE_SECONDS, end)

    def _transcribe(self, session, track, since=0.0):
        job = (session, track)
        if job in self.transcribing:
            # The clip grew meanwhile, so its new end still needs a run.
            self.rerun[job] = min(since, self.rerun.get(job, since))
            return
        self.transcribing.add(job)
        self._show_status()

        def done(words, error):
            self.transcribing.discard(job)
            if not error:
                session.words[track] = words
            if job in self.rerun:
                self._transcribe(session, track, self.rerun.pop(job))
            if session is self.session:
                self.transcript.show_session(session)
            self._show_status()
            if error:
                self.status.setText(f"Transkription fehlgeschlagen: {error}")

        self.jobs.run(lambda: session.transcribe(track, since), done)

    def _enable(self, enabled):
        self.session.enabled = enabled
        self.timeline.update()
        self.transcript.show_session(self.session)
        for track in enabled:
            if track not in self.session.words and (self.session, track) not in self.transcribing:
                self._transcribe(self.session, track)

    def _pick_words(self, words):
        start, end = min(w[1] for w in words), max(w[2] for w in words)
        others = [w for track in self.session.enabled for w in self.session.words.get(track, []) if w not in words]
        before = max((w[2] for w in others if w[2] <= start), default=0.0)
        after = min((w[1] for w in others if w[1] >= end), default=self.session.duration)
        first, last = min(words, key=lambda w: w[1]), max(words, key=lambda w: w[2])
        edges = max(before, start - PADDING), min(after, end + PADDING)
        start, end = self.session.snap(*edges, self.session.enabled, first, last)
        self._add_passage(start, end, [w[0] for w in words])

    def _pick_range(self, start, end):
        self._add_passage(start, end, self._words_between([(start, end)], self.session.enabled))

    def _add_passage(self, start, end, words):
        if not self.session.enabled:
            self.guide.setText("Erst links eine Spur einschalten.")
            return
        passage = Passage(start, end, set(self.session.enabled), library.spoken_name(words).split())
        self.session.history.remember()
        self.session.passages.append(passage)
        self._show_passages()
        self._listen(passage)

    def _remove_passage(self, passage):
        self.session.history.remember()
        self.session.passages = [p for p in self.session.passages if p is not passage]
        if passage is self.active:
            self.player.stop()
            self._activate(None)
        self._show_passages()

    def _show_passages(self):
        while item := self.passage_box.takeAt(0):
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        passages = self.session.passages
        self.cards = []
        for passage in passages:
            title = self.corrections.apply(passage.words)[0] or "Ohne Text"
            details = f"{passage.length:.1f} s".replace(".", ",")
            card = PassageCard(title, details, lambda p=passage: self._remove_passage(p))
            card.clicked.connect(lambda p=passage: self._listen(p))
            self.passage_box.addWidget(card)
            self.cards.append((passage, card))
        if not passages:
            empty = "Noch nichts ausgewählt.\n\nMarkiere im Text, was du als Clip haben willst. Mehrere Stellen gehen auch."
            self.passage_box.addWidget(QLabel(empty, objectName="hint", wordWrap=True))
        self.passage_box.addStretch()
        self.next_button.setText(f"Weiter mit {len(passages)} Stellen" if len(passages) > 1 else "Weiter")
        self.next_button.setEnabled(bool(passages))
        self._show_active()
        self._show_history()
        self._describe(self.session)
        self.transcript.passages = passages
        self.transcript.highlight()
        self.timeline.update()

    def _play_raw(self, start, end, tracks, cuts=()):
        sound = self.session.mix(start, end, tracks, cuts).clip(-1, 1)
        self.player.play(sound, audio.kept(start, end, cuts))

    def _activate(self, passage):
        self.active = passage
        self.timeline.passage = passage
        self.timeline.adjustable = passage is not None
        self.timeline.range = (passage.start, passage.end) if passage else None
        self.timeline.update()
        self._show_active()

    def _show_active(self):
        self.guide.setText(adjust_guide(self.active) if self.active else PICK_GUIDE)
        for passage, card in self.cards:
            card.set_active(passage is self.active)

    def _show_history(self):
        history = self.session.history
        for undo, redo in ((self.undo_button, self.redo_button), (self.edit_undo, self.edit_redo)):
            undo.setEnabled(len(history.past) > history.floor)
            redo.setEnabled(bool(history.future))

    def _listen(self, passage):
        self._activate(passage)
        margin = min(CONTEXT_SECONDS, max(1, (passage.end - passage.start) * 0.3))
        self.timeline.set_view(passage.start - margin, passage.end + margin)
        self._play_raw(passage.start, passage.end, passage.tracks, passage.cuts)

    def _words_inside(self, passage):
        parts = audio.kept(passage.start, passage.end, passage.cuts)
        return library.spoken_name(self._words_between(parts, passage.tracks)).split()

    def _words_between(self, parts, tracks):
        words = [word for _, _, line in to_lines(self.session, tracks) for word in line]
        return [text for text, start, end in words if any(a <= (start + end) / 2 <= b for a, b in parts)]

    def _adjust_active(self, start, end):
        def move(passage):
            passage.start, passage.end = start, end

        self._change([self.active], move)

    def _change(self, passages, action):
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
            self._play_raw(chosen.start, chosen.end, chosen.tracks, chosen.cuts)
        else:
            self._listen(chosen)

    def _cut(self, start, end):
        candidates = [self.active] if self.active else self.session.passages
        touched = [p for p in candidates if p.start < end and start < p.end]
        if touched:
            self._change(touched, lambda p: p.cut(start, end))
        else:
            self.guide.setText("Zum Rausschneiden erst eine Stelle markieren.")

    def _restore(self, cuts):
        candidates = [self.active] if self.active else self.session.passages
        touched = [p for p in candidates if any(cut in cuts for cut in p.cuts)]
        if touched:
            self._change(touched, lambda p: p.restore(cuts))

    def _undo(self, back):
        focused = self.focusWidget()
        if isinstance(focused, QLineEdit):
            focused.undo() if back else focused.redo()
            return
        if not self.session or self.saving or not self.session.history.step(back):
            return
        self.player.stop()
        if self.pages.currentIndex() == 1:
            self._show_edges()
            self._changed()
        else:
            self._activate(self.active if any(p is self.active for p in self.session.passages) else None)
            self._show_passages()

    def _seek(self, moment):
        self._activate(None)
        self._play_from(moment)

    def _play_from(self, moment):
        self._show_moment(moment)
        self._play_raw(moment, self.session.duration, self.session.enabled)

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
        timeline.playhead = moment
        if not editing:
            self.position = moment
            self.transcript.follow(moment)
        timeline.update()
        self.play_button.setText("Stopp" if self.player.playing else "Anhören")
        self.space_button.setText("Pause" if self.player.playing else "Abspielen")

    def _space(self):
        if self.player.playing:
            self.player.stop()
        elif self.pages.currentIndex() == 1:
            self._play_result()
        elif self.session:
            finished = self.position is None or self.position > self.session.duration - 0.1
            self._play_from(self.timeline.view[0] if finished else self.position)

    def _confirm(self):
        action = self.next_button if self.pages.currentIndex() == 0 else self.ok_button
        action.click()

    def _escape(self):
        self.player.stop()

    # Editing

    def _begin(self):
        self.player.stop()
        self.queue_timer.stop()
        self.index = 0
        self.passages = list(self.session.passages)
        self.pages.setCurrentIndex(1)
        self._show_passage()

    def _show_passage(self):
        self.player.stop()
        if self.index >= len(self.passages):
            self._leave_edit()
            return
        passage = self.passages[self.index]
        self.progress.setText(f"Stelle {self.index + 1} von {len(self.passages)}")
        last = self.index + 1 == len(self.passages)
        self.ok_button.setText("Speichern" if last else "Speichern, nächste Stelle")
        limits = (max(0, passage.start - CONTEXT_SECONDS), min(self.session.duration, passage.end + CONTEXT_SECONDS))
        self.edit_timeline.show_session(self.session, limits, limits)
        self.session.history.floor = len(self.session.history.past)
        self.session.history.future.clear()
        self._show_edges()
        self.edit_timeline.setFocus()
        name, used = self.corrections.apply(passage.words)
        self.name.setText(name)
        self.learned.setText("Gelernt: " + ", ".join(f"{h} → {m} ({n}×)" for h, m, n in used))
        self.learned.setVisible(bool(used))
        self.name.setCursorPosition(0)
        self.trigger.clear()
        self.folders.reset()
        self._render()

    def _show_edges(self):
        passage = self.passages[self.index]
        self.edit_timeline.enabled = passage.tracks
        self.edit_timeline.range = (passage.start, passage.end)
        self.edit_timeline.cuts = passage.cuts
        self.edit_guide.setText(adjust_guide(passage))
        self.edit_timeline.update()
        self.edit_tracks.show_tracks(self.session, passage.tracks)
        self._show_history()

    def _leave_edit(self):
        self.session.history.floor = 0
        self.player.stop()
        self.render_timer.stop()
        self.render_id += 1
        self.pages.setCurrentIndex(0)
        self._show_session()
        self.queue_timer.start()

    def _edit_enable(self, tracks):
        self._edit(lambda passage: setattr(passage, "tracks", tracks))

    def _edit(self, action):
        self.session.history.remember()
        action(self.passages[self.index])
        self._show_edges()
        self._changed()

    def _edit_cut(self, start, end):
        self._edit(lambda passage: passage.cut(start, end))

    def _edit_restore(self, cuts):
        self._edit(lambda passage: passage.restore(cuts))

    def _adjust(self, start, end):
        def move(passage):
            passage.start, passage.end = start, end

        self._edit(move)

    def _fade_changed(self, value):
        self.settings.setValue("fade", value / 100)
        self._changed()

    def _changed(self):
        self.player.stop()
        self.render_id += 1
        self.sound = None
        self.ok_button.setEnabled(False)
        self.play_button.setEnabled(False)
        self.render_timer.start()

    def _render(self):
        self.render_id += 1
        current, passage = self.render_id, self.passages[self.index]
        self.sound = None
        self.ok_button.setEnabled(False)
        self.play_button.setEnabled(False)
        self.error.clear()
        start, end, tracks, cuts = passage.start, passage.end, set(passage.tracks), list(passage.cuts)
        session, fade = self.session, self.fade.value() / 100

        def done(sound, error):
            if current != self.render_id:
                return
            if error:
                self.error.setText(str(error))
                return
            self.sound = sound
            self.ok_button.setEnabled(True)
            self.play_button.setEnabled(True)
            self.parts = audio.kept(start, end, cuts)
            self.player.play(sound, self.parts)

        self.jobs.run(lambda: audio.render(session.mix(start, end, tracks, cuts), fade), done)

    def _play_result(self):
        if self.player.playing:
            self.player.stop()
        elif self.sound is not None:
            self.player.play(self.sound, self.parts)

    def _skip(self):
        self.index += 1
        self._show_passage()

    def _save(self):
        if not self.folders.finish():
            return
        self.player.stop()
        sound, passage = self.sound, self.passages[self.index]
        folder, name = self.folders.target, self.name.text()
        phrases = library.to_phrases(self.trigger.text())
        self._lock(True)

        def done(_, error):
            self._lock(False)
            if error:
                self.error.setText(str(error))
                return
            self.session.saved += 1
            self._learn(passage.words, name)
            self.session.passages = [p for p in self.session.passages if p is not passage]
            self.session.history.clear()
            self._skip()

        self.jobs.run(lambda: library.save(sound, folder, name, phrases), done)

    def _learn(self, words, name):
        self.corrections.learn(words, name)
        try:
            self.corrections.save()
        except OSError as error:
            QMessageBox.warning(self, "Clipper", f"Gelernte Korrekturen nicht gespeichert: {error}")

    def _lock(self, locked):
        self.saving = locked
        self.pages.widget(1).setEnabled(not locked)
        self.clip_list.setEnabled(not locked)

    # Finishing

    def _keep(self):
        for path, _ in self.session.clips:
            target = CLIPS / path.name
            if target.exists() and path.exists() and filecmp.cmp(path, target):
                path.unlink()
            elif target.exists():
                QMessageBox.warning(self, "Clipper", f"{target} gibt es schon, das Video bleibt in {QUEUE}.")
            elif path.exists():
                path.rename(target)
        self._close_session()

    def _delete(self):
        for path, _ in self.session.clips:
            if path.exists() and not QFile(path).moveToTrash():
                QMessageBox.warning(self, "Clipper", f"{path.name} ließ sich nicht in den Papierkorb verschieben.")
                return
        self._close_session()

    def _close_session(self):
        self.player.stop()
        i = self.sessions.index(self.session)
        self.sessions.pop(i)
        self.seen.difference_update(path for path, _ in self.session.clips)
        self.clip_list.blockSignals(True)
        self.clip_list.takeItem(i)
        self.clip_list.blockSignals(False)
        if self.sessions:
            self._switch(self.clip_list.currentRow())
        elif not self.waiting and not self.loading:
            self.close()

    def closeEvent(self, event):
        self.player.stop()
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

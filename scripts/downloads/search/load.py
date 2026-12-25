"""Erkennt, ob andere Programme gerade Leistung brauchen."""

import ctypes
import json
import os
import signal
import threading
import time
from pathlib import Path

from common import DATA

CPU_PAUSE, CPU_RESUME = 25, 20
CPU_PAUSE_CAPTIONS = 60
GPU_PAUSE, GPU_RESUME = 30, 20
MIN_FREE_MB = 1500
CALM_SECONDS = 10
STATE = DATA / "state.json"


def yield_to_everyone():
    """SCHED_IDLE: der Kernel gibt uns nur Rechenzeit, die sonst niemand will. Gilt auch für Kindprozesse."""
    os.nice(19 - os.nice(0))
    os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0))


def die_with_parent():
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)


def _processes():
    out = {}
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            raw = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            continue
        name, rest = raw[raw.index("(") + 1 : raw.rindex(")")], raw[raw.rindex(")") + 2 :].split()
        out[int(pid)] = (name, int(rest[1]), int(rest[11]) + int(rest[12]), int(rest[13]) + int(rest[14]))
    return out


def _own(procs, root):
    """Suchdienst und Indexer samt Kindern, dazu Ollama, das für uns rechnet."""
    own = {root} | {p for p, (name, *_) in procs.items() if "ollama" in name}
    while True:
        more = {p for p, (_, parent, *_) in procs.items() if parent in own} - own
        if not more:
            return own
        own |= more


def _gpu_clients(skip):
    """Rechenzeit je GPU-Client. Ollama läuft als anderer Nutzer und taucht hier deshalb nie auf."""
    out = {}
    for pid in filter(str.isdigit, os.listdir("/proc")):
        if int(pid) in skip:
            continue
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                if not os.readlink(f"/proc/{pid}/fd/{fd}").startswith("/dev/dri"):
                    continue
                info = dict(
                    line.split(":", 1) for line in Path(f"/proc/{pid}/fdinfo/{fd}").read_text().splitlines() if ":" in line
                )
                for engine in ("gfx", "compute"):
                    if value := info.get(f"drm-engine-{engine}"):
                        out[(info.get("drm-pdev"), info.get("drm-client-id"), engine)] = int(value.split()[0])
        except OSError:
            continue
    return out


def _free_mb():
    for line in open("/proc/meminfo"):
        if line.startswith("MemAvailable"):
            return int(line.split()[1]) // 1024
    return 1 << 20


class Governor(threading.Thread):
    def __init__(self, publish=False):
        super().__init__(daemon=True)
        self.free = threading.Event()
        self.captions = threading.Event()
        self.measured = threading.Event()
        self.workers = []
        self.publish = publish
        self.reason = "erste Messung"
        self.since = time.time()

    @property
    def paused(self):
        return not self.free.is_set()

    def paused_for(self):
        return time.time() - self.since if self.paused else 0

    def wait_for_captions(self, unload):
        """Kurze Lastspitzen abwarten, bei längeren das Bildmodell aus dem Grafikspeicher werfen."""
        if not self.captions.wait(timeout=15):
            unload()
            self.captions.wait()

    def signal_workers(self, sig):
        for pid in self.workers:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass

    def _sample(self):
        cpu = [int(x) for x in open("/proc/stat").readline().split()[1:9]]
        procs = _processes()
        own = _own(procs, os.getppid())
        return time.time(), sum(cpu), sum(cpu) - cpu[3] - cpu[4], procs, own, _gpu_clients(own)

    @staticmethod
    def _others(before, now):
        """CPU- und GPU-Last fremder Programme in Prozent."""
        old, procs, own = before[3], now[3], now[4]
        foreign = seen = reaped = 0
        for pid, (_, parent, used, children) in procs.items():
            known = old.get(pid)
            delta = used - (known[2] if known else 0)
            seen += delta
            if pid in own:
                reaped += children - (known[3] if known else 0)
            elif parent != 2:
                foreign += delta
        # Processes that started and ended between two samples show up only in the total.
        # Those that our own processes reaped (ffmpeg) must not count as foreign load.
        foreign += max(0, now[2] - before[2] - seen - reaped)
        cpu = 100 * foreign / max(now[1] - before[1], 1)
        gpu = sum(max(0, v - before[5].get(k, v)) for k, v in now[5].items())
        return cpu, 100 * gpu / ((now[0] - before[0]) * 1e9)

    def run(self):
        before = self._sample()
        calm = None
        while True:
            time.sleep(1)
            now = self._sample()
            cpu, gpu = self._others(before, now)
            before = now
            memory = _free_mb()
            reason = (
                f"CPU zu {cpu:.0f} % von anderen Programmen belegt" if cpu > CPU_PAUSE
                else f"GPU zu {gpu:.0f} % von anderen Programmen belegt" if gpu > GPU_PAUSE
                else f"nur noch {memory} MB RAM frei" if memory < MIN_FREE_MB else None
            )
            if gpu > GPU_PAUSE or memory < MIN_FREE_MB or cpu > CPU_PAUSE_CAPTIONS:
                self.captions.clear()
            elif not self.paused or cpu < CPU_PAUSE_CAPTIONS / 2 and gpu < GPU_RESUME:
                self.captions.set()
            first = not self.measured.is_set()
            if reason:
                calm = None
                if first or not self.paused:
                    self._pause(reason)
            elif self.paused:
                if cpu < CPU_RESUME and gpu < GPU_RESUME:
                    calm = calm or time.time()
                    if first or time.time() - calm >= CALM_SECONDS:
                        self._resume()
                else:
                    calm = None
            if first:
                self.measured.set()

    def _pause(self, reason):
        self.free.clear()
        self.reason, self.since = reason, time.time()
        self.signal_workers(signal.SIGSTOP)
        self._report()

    def _resume(self):
        self.reason = None
        self.signal_workers(signal.SIGCONT)
        self.free.set()
        self._report()

    def _report(self):
        if self.publish:
            STATE.write_text(json.dumps({"pid": os.getpid(), "paused": self.reason}))
            print(f"pausiert: {self.reason}" if self.reason else "läuft", flush=True)

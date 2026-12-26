"""Project-local resource supervisor for benchmark workloads (Phase 2C).

Floor: host available RAM must stay >= 2 GB. A workload starts only with floor + headroom free; further cases are admitted only above
floor + margin. Two consecutive samples below the floor trigger `on_breach` once (stop PILOT's own workload) and block admission.
It never touches any process other than what `on_breach` was given.

After a breach the workload is stopped, so waiting for it is pointless: harness poll loops call `pause` (which raises), and a run
executed under `guarded` is marked invalid."""
from __future__ import annotations

import contextlib
import ctypes
import os
import subprocess
import threading
import time

FLOOR_GB = 2.0
HEADROOM_GB = 1.2          # start requirement above the floor: worker peak 369 MiB + Chromium + evaluator container (Phase 2B resource_benchmarks.json), rounded up


class ResourceBlocked(RuntimeError):
    pass


def free_ram_gb() -> float:
    if os.name == "nt":
        class MS(ctypes.Structure):
            _fields_ = [("l", ctypes.c_ulong), ("load", ctypes.c_ulong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong), ("tpf", ctypes.c_ulonglong), ("apf", ctypes.c_ulonglong), ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]
        m = MS(); m.l = ctypes.sizeof(MS); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)); return m.ap / 2**30
    with open("/proc/meminfo") as fh:
        return next(int(line.split()[1]) for line in fh if line.startswith("MemAvailable:")) / 2**20


def stop_pilot_worker() -> None:
    """Default breach action: stop only the PILOT worker container (the one that runs browsers). Leases expire and reconcile on restart."""
    subprocess.run(["docker", "stop", f"{os.environ.get('PILOT_PROJECT', 'pilot_p1')}-worker-1"], capture_output=True, timeout=60)


_active: list["Supervisor"] = []          # supervisors whose sampling is running; `pause` consults them


def pause(seconds: float) -> None:
    """A harness poll interval. Raises ResourceBlocked as soon as an active supervisor has seen a floor breach."""
    for s in _active: s.check()
    time.sleep(seconds)
    for s in _active: s.check()


@contextlib.contextmanager
def guarded(sup: "Supervisor", run):
    """Supervise the work of one artifacts run. A breach ends it with ResourceBlocked and leaves INVALID.json in the run."""
    try:
        with sup: yield sup
        sup.check()
    except ResourceBlocked as e:
        run.write_json("INVALID.json", {"valid": False, "reason": str(e), "resources": sup.report()})
        raise


class Supervisor:
    def __init__(self, *, floor_gb: float = FLOOR_GB, headroom_gb: float = HEADROOM_GB, margin_gb: float = 0.25, breach_samples: int = 2,
                 reader=free_ram_gb, sleep=time.sleep, clock=time.monotonic, on_breach=None):
        self.floor, self.headroom, self.margin, self.breach_samples = floor_gb, headroom_gb, margin_gb, breach_samples
        self.reader, self.sleep, self.clock, self.on_breach = reader, sleep, clock, on_breach
        self.events: list[dict] = []; self.breached = False; self.min_free_gb = float("inf"); self.samples = 0; self._low = 0
        self._stop = threading.Event(); self._thread: threading.Thread | None = None; self._lock = threading.Lock()

    def sample(self) -> float:
        free = self.reader()
        with self._lock:
            self.samples += 1; self.min_free_gb = min(self.min_free_gb, free); self._low = self._low + 1 if free < self.floor else 0
            if self._low >= self.breach_samples and not self.breached:
                self.breached = True; self.events.append({"t": time.time(), "event": "floor_breach", "free_gb": round(free, 2)})
                if self.on_breach: self.on_breach()
        return free

    def check(self) -> None:
        if self.breached: raise ResourceBlocked("free RAM crossed the floor; PILOT workload stopped")

    def admit(self, *, start: bool = False, max_wait_s: float = 600) -> None:
        """Block until there is enough free memory to start a workload (`start`) or admit one more case. Raises ResourceBlocked."""
        need = self.floor + (self.headroom if start else self.margin); t0 = self.clock(); paused = False
        while True:
            self.check()
            free = self.sample()
            if free >= need and not self.breached:
                if paused: self.events.append({"t": time.time(), "event": "resumed", "free_gb": round(free, 2)})
                return
            if not paused: paused = True; self.events.append({"t": time.time(), "event": "paused", "free_gb": round(free, 2), "need_gb": round(need, 2)})
            if self.clock() - t0 > max_wait_s: raise ResourceBlocked(f"free RAM {free:.2f} GB < {need:.2f} GB after {max_wait_s:.0f}s")
            self.sleep(5)

    def __enter__(self) -> "Supervisor":
        def loop():
            while not self._stop.wait(2.0): self.sample()
        self._stop.clear(); _active.append(self)
        self._thread = threading.Thread(target=loop, daemon=True); self._thread.start(); return self

    def __exit__(self, *exc) -> None:
        self._stop.set(); self._thread.join(timeout=5); _active.remove(self)

    def report(self) -> dict:
        return {"floor_gb": self.floor, "start_headroom_gb": self.headroom, "admit_margin_gb": self.margin, "samples": self.samples,
                "min_free_gb": None if self.min_free_gb == float("inf") else round(self.min_free_gb, 2), "breached": self.breached, "valid": not self.breached, "events": self.events}

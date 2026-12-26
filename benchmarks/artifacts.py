"""Immutable benchmark run directories (Phase 2C).

artifacts/<phase>/<UTC>-<name>-<hex>/   one directory per run, never reused
  * whole files are written atomically and never replace an existing file (temp file + hard link)
  * row journals are append-only (fsync per row) so an interrupted run can resume without repeating cases
  * finalize() writes manifest.json (SHA-256 of every file) and closes the run; verify() reports missing / modified / added files
Historical phases are closed: nothing here can create or open a run in them."""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import pathlib
import secrets
import stat

ROOT = pathlib.Path(__file__).resolve().parents[1] / "artifacts"
CLOSED_PHASES = ("phase0", "phase1", "phase2", "phase2b")
MANIFEST = "manifest.json"
META = "run.json"


class ArtifactError(RuntimeError):
    pass


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")


def _sha(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _files(d: pathlib.Path) -> dict[str, pathlib.Path]:
    return {p.relative_to(d).as_posix(): p for p in sorted(d.rglob("*")) if p.is_file() and p.name != MANIFEST}


class Run:
    def __init__(self, directory: pathlib.Path, meta: dict):
        self.dir, self.meta = directory, meta
        self.run_id, self.phase = meta["run_id"], meta["phase"]

    @classmethod
    def create(cls, phase: str, name: str, *, root: pathlib.Path | None = None, meta: dict | None = None) -> "Run":
        if phase in CLOSED_PHASES: raise ArtifactError(f"{phase} is a closed historical phase")
        run_id = f"{_now()}-{name}-{secrets.token_hex(3)}"
        d = pathlib.Path(root or ROOT) / phase / run_id
        d.mkdir(parents=True, exist_ok=False)
        r = cls(d, {"run_id": run_id, "phase": phase, "name": name, "created_utc": _now(), "meta": meta or {}})
        r.write_json(META, r.meta)
        return r

    @classmethod
    def open(cls, directory, phase: str, *, root: pathlib.Path | None = None) -> "Run":
        d = pathlib.Path(directory).resolve()
        if phase in CLOSED_PHASES or d.parent != (pathlib.Path(root or ROOT) / phase).resolve(): raise ArtifactError(f"{d} is not a {phase} run directory")
        r = cls(d, json.loads((d / META).read_text(encoding="utf-8")))
        if r.phase != phase: raise ArtifactError(f"run belongs to {r.phase}")
        return r

    @property
    def complete(self) -> bool:
        return (self.dir / MANIFEST).exists()

    def path(self, name: str) -> pathlib.Path:
        p = (self.dir / name).resolve()
        if pathlib.Path(name).is_absolute() or not p.is_relative_to(self.dir.resolve()): raise ArtifactError(f"{name!r} escapes the run directory")
        return p

    def _writable(self) -> None:
        if self.complete: raise ArtifactError(f"run {self.run_id} is complete and immutable")

    def write_bytes(self, name: str, data: bytes) -> pathlib.Path:
        self._writable(); p = self.path(name); p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{secrets.token_hex(4)}.tmp")
        try:
            with tmp.open("xb") as fh: fh.write(data); fh.flush(); os.fsync(fh.fileno())
            try: os.link(tmp, p)                      # atomic, and fails instead of replacing an existing file
            except FileExistsError: raise ArtifactError(f"refusing to overwrite {p}") from None
        finally:
            tmp.unlink(missing_ok=True)
        return p

    def write_json(self, name: str, obj) -> pathlib.Path:
        return self.write_bytes(name, json.dumps(obj, indent=1, default=str).encode())

    def write_text(self, name: str, text: str) -> pathlib.Path:
        return self.write_bytes(name, text.encode())

    def rows(self, name: str) -> list[dict]:
        p = self.path(name)
        if not p.exists(): return []
        out = []
        for line in p.read_bytes().split(b"\n"):
            try: out.append(json.loads(line))
            except ValueError: continue               # an interrupted write leaves at most one unparsable line; it is not a completed row
        return out

    def append_row(self, name: str, row: dict, key: str = "case") -> None:
        self._writable(); p = self.path(name); p.parent.mkdir(parents=True, exist_ok=True)
        if any(r.get(key) == row.get(key) for r in self.rows(name)): raise ArtifactError(f"duplicate row for {key}={row.get(key)!r}")
        torn = p.exists() and p.stat().st_size > 0 and not p.read_bytes().endswith(b"\n")
        with p.open("ab") as fh:
            fh.write((b"\n" if torn else b"") + json.dumps(row, default=str).encode() + b"\n"); fh.flush(); os.fsync(fh.fileno())

    def finalize(self, extra: dict | None = None) -> pathlib.Path:
        files = {n: {"sha256": _sha(p), "bytes": p.stat().st_size} for n, p in _files(self.dir).items()}
        out = self.write_json(MANIFEST, {**self.meta, "completed_utc": _now(), "result": extra or {}, "files": files})
        for p in [*_files(self.dir).values(), out]: os.chmod(p, stat.S_IREAD)
        return out


def verify(directory) -> dict:
    d = pathlib.Path(directory)
    listed = json.loads((d / MANIFEST).read_text(encoding="utf-8"))["files"]
    present = _files(d)
    return {"missing": sorted(set(listed) - set(present)), "added": sorted(set(present) - set(listed)),
            "modified": sorted(n for n in set(listed) & set(present) if _sha(present[n]) != listed[n]["sha256"])}


def supersede(directory, reason: str) -> pathlib.Path:
    """Move a run that must not be cited into <phase>/superseded/. Nothing is deleted."""
    d = pathlib.Path(directory); dst = d.parent / "superseded" / d.name
    dst.parent.mkdir(exist_ok=True)
    if dst.exists(): raise ArtifactError(f"{dst} exists")
    d.rename(dst)
    (dst.parent / (d.name + ".reason.txt")).write_text(reason, encoding="utf-8")
    return dst

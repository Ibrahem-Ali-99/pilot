"""Overwrite protection for benchmark outputs (Phase 2B). Existing non-empty files are never overwritten or appended to
unless PILOT_ALLOW_OVERWRITE=1 is set explicitly. Historical dirs (artifacts/phase0..2b) are always protected."""
import os, pathlib
PROTECTED = ("phase0", "phase1", "phase2", "phase2b")
def check(path, *, appending_ok: bool = False) -> pathlib.Path:
    p = pathlib.Path(path).resolve()
    parts = {x.lower() for x in p.parts}
    if parts & set(PROTECTED) and "artifacts" in parts and os.environ.get("PILOT_ALLOW_HISTORICAL") != "1":
        raise SystemExit(f"REFUSED: {p} is inside a protected historical artifact directory; create a run with benchmarks/artifacts.py instead")
    if p.exists() and p.stat().st_size > 0 and not appending_ok and os.environ.get("PILOT_ALLOW_OVERWRITE") != "1":
        raise SystemExit(f"REFUSED: {p} exists; choose a new output path (or PILOT_ALLOW_OVERWRITE=1)")
    p.parent.mkdir(parents=True, exist_ok=True); return p

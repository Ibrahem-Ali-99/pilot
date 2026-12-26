"""Protects historical benchmark evidence at the file-system level: every file in a closed phase is made read-only (contents untouched),
so ANY script that tries to overwrite or delete it fails. --verify compares the files with the SHA-256 protection manifest."""
import hashlib, json, os, pathlib, stat, sys
ROOT = pathlib.Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "artifacts" / "phase2c" / "historical_protection_manifest.json"


def verify() -> dict:
    files = json.loads(MANIFEST.read_text())["files"]
    present = {p.relative_to(ROOT).as_posix(): p for d in ("phase0", "phase1", "phase2", "phase2b") for p in (ROOT / "artifacts" / d).rglob("*") if p.is_file()}
    return {"checked": len(files), "missing": sorted(set(files) - set(present)), "added": sorted(set(present) - set(files)),
            "modified": sorted(n for n in set(files) & set(present) if hashlib.sha256(present[n].read_bytes()).hexdigest() != files[n]["sha256"])}


if __name__ == "__main__":
    if "--apply" in sys.argv:
        for n in json.loads(MANIFEST.read_text())["files"]: os.chmod(ROOT / n, stat.S_IREAD)
    r = verify(); print(json.dumps(r)); sys.exit(1 if r["missing"] or r["modified"] or r["added"] else 0)

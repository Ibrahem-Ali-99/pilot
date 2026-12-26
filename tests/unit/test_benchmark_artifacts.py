"""Immutable benchmark run directories (Phase 2C). All writes go to pytest temporary directories."""
import json, os, pathlib, sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "benchmarks"))
import artifacts as A


def make(tmp_path, name="t", phase="phase2c"): return A.Run.create(phase, name, root=tmp_path, meta={"k": 1})


def test_existing_results_cannot_be_overwritten(tmp_path):
    r = make(tmp_path); r.write_json("summary.json", {"v": 1})
    with pytest.raises(A.ArtifactError): r.write_json("summary.json", {"v": 2})
    assert json.loads((r.dir / "summary.json").read_text()) == {"v": 1}


def test_reruns_create_new_run_directories(tmp_path):
    a, b = make(tmp_path), make(tmp_path)
    assert a.dir != b.dir and a.run_id != b.run_id


def test_phases_cannot_share_output(tmp_path):
    r = make(tmp_path)
    assert r.dir.parent == tmp_path / "phase2c"
    with pytest.raises(A.ArtifactError): A.Run.open(r.dir, "phase2b", root=tmp_path)          # another phase may not resume or write this run
    for name in ("../phase2b/x.json", "..\\x.json", str(tmp_path / "abs.json")):
        with pytest.raises(A.ArtifactError): r.write_json(name, {})


def test_historical_phases_are_refused(tmp_path):
    for p in ("phase0", "phase1", "phase2", "phase2b"):
        with pytest.raises(A.ArtifactError): A.Run.create(p, "x", root=tmp_path)


def test_interrupted_write_leaves_no_partial_artifact(tmp_path, monkeypatch):
    r = make(tmp_path)
    monkeypatch.setattr(os, "link", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt): r.write_json("summary.json", {"v": 1})
    assert not (r.dir / "summary.json").exists() and not list(r.dir.glob("*.tmp"))


def test_rows_persist_incrementally_and_resume_without_duplicates(tmp_path):
    r = make(tmp_path); r.append_row("rows.jsonl", {"case": "a"}); r.append_row("rows.jsonl", {"case": "b"})
    with (r.dir / "rows.jsonl").open("a", encoding="utf-8") as fh: fh.write('{"case": "c", "trunc')          # process killed mid-write
    r2 = A.Run.open(r.dir, "phase2c", root=tmp_path)
    assert [x["case"] for x in r2.rows("rows.jsonl")] == ["a", "b"]
    with pytest.raises(A.ArtifactError): r2.append_row("rows.jsonl", {"case": "a"})
    r2.append_row("rows.jsonl", {"case": "c"})
    assert [x["case"] for x in r2.rows("rows.jsonl")] == ["a", "b", "c"]


def test_completed_run_is_immutable(tmp_path):
    r = make(tmp_path); r.append_row("rows.jsonl", {"case": "a"}); r.finalize()
    with pytest.raises(A.ArtifactError): r.append_row("rows.jsonl", {"case": "b"})
    with pytest.raises(A.ArtifactError): r.write_json("more.json", {})
    with pytest.raises(A.ArtifactError): r.finalize()


def test_manifest_identifies_missing_modified_and_added(tmp_path):
    r = make(tmp_path); r.write_json("a.json", 1); r.write_json("b.json", 2); r.finalize()
    assert A.verify(r.dir) == {"missing": [], "modified": [], "added": []}
    os.chmod(r.dir / "a.json", 0o666); (r.dir / "a.json").write_text("9")
    os.chmod(r.dir / "b.json", 0o666); (r.dir / "b.json").unlink(); (r.dir / "c.json").write_text("3")
    assert A.verify(r.dir) == {"missing": ["b.json"], "modified": ["a.json"], "added": ["c.json"]}
    m = json.loads((r.dir / "manifest.json").read_text())
    assert m["run_id"] == r.run_id and m["phase"] == "phase2c" and m["meta"]["k"] == 1


def test_supersede_moves_run_without_deleting(tmp_path):
    r = make(tmp_path); r.write_json("a.json", 1); r.finalize()
    dst = A.supersede(r.dir, "harness defect")
    assert not r.dir.exists() and dst.parent.name == "superseded" and (dst / "a.json").exists()
    assert "harness defect" in (dst.parent / (dst.name + ".reason.txt")).read_text()

"""Model benchmark for the T3 proposal task. Runs run_resolution.py system C (LLM-only proposals over the T2 shortlist, NO validator) per model/config on a fixed case sample,
sampling Ollama/GPU/host-RAM before, during-idle and after. Usage: python model_bench.py --model NAME [--num-gpu 0] --limit N --tag TAG"""
import argparse, json, pathlib, subprocess, sys, time, urllib.request
ROOT = pathlib.Path(__file__).resolve().parents[2]; PY = ROOT / ".venv-p1" / "Scripts" / "python.exe"


def ps() -> dict:
    return json.load(urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=5))


def snap() -> dict:
    g = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits"], capture_output=True, text=True).stdout.strip().split(",")
    ram = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory"], capture_output=True, text=True).stdout.strip()
    return {"t": time.time(), "gpu_used_mib": int(g[0]), "gpu_total_mib": int(g[1]), "host_free_ram_gb": round(int(ram) / 1048576, 2), "ollama_loaded": [{"name": m["name"], "size_vram": m.get("size_vram"), "size": m.get("size")} for m in ps().get("models", [])]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--model", required=True); ap.add_argument("--num-gpu", type=int); ap.add_argument("--limit", type=int, default=120); ap.add_argument("--tag", required=True); ap.add_argument("--split", default="dev")
    a = ap.parse_args(); import os, sys; sys.path.insert(0, str(ROOT / "benchmarks")); import guard; out = guard.check(pathlib.Path(os.environ.get("PILOT_ARTIFACT_DIR", "artifacts/phase2b")) / "model_runs" / f"{a.tag}.jsonl"); out.parent.mkdir(parents=True, exist_ok=True); out.unlink(missing_ok=True)
    before = snap(); t0 = time.time()
    cmd = [str(PY), str(ROOT / "benchmarks/phase2/run_resolution.py"), "--split", a.split, "--systems", "C", "--model", a.model, "--out", str(out), "--limit", str(a.limit)] + (["--num-gpu", str(a.num_gpu)] if a.num_gpu is not None else [])
    r = subprocess.run(cmd, capture_output=True, text=True); mid = snap()
    meta = {"tag": a.tag, "model": a.model, "num_gpu": a.num_gpu, "wall_s": round(time.time() - t0, 1), "before": before, "after_run": mid, "stdout_tail": r.stdout[-300:], "stderr_tail": r.stderr[-300:]}
    out.with_suffix(".meta.json").write_text(json.dumps(meta, indent=1)); print(json.dumps({k: meta[k] for k in ("tag", "wall_s")}), mid)

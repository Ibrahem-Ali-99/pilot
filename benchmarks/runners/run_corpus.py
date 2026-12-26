"""Run a mode over the development corpus. Usage: run_corpus.py <mode> [--limit N] [--variants ABC] [--out FILE]"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "experiments" / "fixtures"), str(ROOT / "experiments" / "executor"), str(ROOT / "benchmarks" / "scorers")]
os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(ROOT / ".browsers")
import common, evaluator, workflow  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode"); ap.add_argument("--limit", type=int); ap.add_argument("--variants", default="ABCDEF")
    ap.add_argument("--ids", default=""); ap.add_argument("--model", default="qwen2.5vl:3b"); ap.add_argument("--out")
    a = ap.parse_args()
    default_out = "deterministic_results.jsonl" if a.mode == "det" else "assisted_results.jsonl"
    out = Path(a.out) if a.out else ROOT / "artifacts" / "phase0" / default_out
    s = common.ensure_secrets()
    cases = [c for c in evaluator.build_corpus() if c["variant"] in a.variants and (not a.ids or c["case_id"] in a.ids.split(","))]
    if a.limit: cases = cases[: a.limit]
    cfg = workflow.ExecConfig("http://127.0.0.1:47101", "http://127.0.0.1:47102", s["crm_token"], s["portal_user"], s["portal_password"],
                              ROOT / "artifacts" / "phase0" / "evidence" / a.mode, [common.SECRET_MARKER], model=a.model)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        ex = workflow.Executor(cfg, a.mode, pw=pw, browser=browser)
        with out.open("a", encoding="utf-8") as f:
            for c in cases:
                common.reset_state(c["variant"], c["fault"])
                res = ex.run_case(c["case_id"], c["variant"], c["source_id"])
                d = res.model_dump()
                d["score"] = evaluator.score(c, d)
                d.update({"case": c, "ts": time.time(), "model": a.model if "llm" in a.mode else None})
                f.write(json.dumps(d) + "\n"); f.flush()
                print(f"{c['case_id']} {a.mode:9s} {res.status:9s} {d['score']['class']:16s} {res.error_category} ai={res.ai_calls} {res.duration_s}s", flush=True)
        browser.close()


if __name__ == "__main__":
    main()

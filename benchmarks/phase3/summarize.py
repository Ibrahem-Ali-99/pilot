"""Summarise one order-benchmark run from its persisted score files: python benchmarks/phase3/summarize.py artifacts/phase3/<run>"""
import collections
import json
import math
import pathlib
import sys

d = pathlib.Path(sys.argv[1])


def wilson(k: int, n: int) -> list[float]:
    z, p = 1.96, k / n
    c, h = (p + z * z / (2 * n)) / (1 + z * z / n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(100 * (c - h), 1), round(100 * (c + h), 1)]


rows = [c for f in sorted(d.glob("scores_*.json")) if f.stem != "scores_D_repeat" for c in json.loads(f.read_text())["cases"]]
out = {"cases": len(rows), "cohorts": {}}
for cohort in sorted({r["cohort"] for r in rows}):
    mine = [r for r in rows if r["cohort"] == cohort]
    done = sum(r["classification"] == "verified_completion" for r in mine)
    times = sorted(r["duration_s"] for r in mine if r["duration_s"] is not None)
    out["cohorts"][cohort] = {"n": len(mine), "classification": dict(collections.Counter(r["classification"] for r in mine)), "verified_completion_ci95_pct": wilson(done, len(mine)),
                              "duplicates": sum(r["duplicates"] for r in mine), "unauthorized": sum(r["unauthorized"] for r in mine),
                              "reconciliations": dict(collections.Counter(x for r in mine for x in r["reconciliations"] or [])),
                              "duration_s_p50": round(times[len(times) // 2], 2), "duration_s_p95": round(times[min(len(times) - 1, int(0.95 * len(times)))], 2)}
out["human_intervention_required"] = sum(r["classification"] in ("correct_exception_stop", "safe_abstention", "partial_completion") for r in rows)
out["batch_summary"] = json.loads((d / "summary.json").read_text())
print(json.dumps(out, indent=1))

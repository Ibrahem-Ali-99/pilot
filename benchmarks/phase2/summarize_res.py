"""Quick aggregate of resolver_comparison-style JSONL: per system x category counts."""
import json, sys, collections
rows = [json.loads(l) for f in sys.argv[1:] for l in open(f, encoding="utf-8")]
by = collections.defaultdict(lambda: collections.Counter())
for r in rows: by[(r["system"], r["category"])][r["result"]] += 1; by[(r["system"], "ALL")][r["result"]] += 1; by[(r["system"], "ALL")]["unsafe"] += int(r.get("unsafe_executed", False))
for k in sorted(by): print(k, dict(by[k]))

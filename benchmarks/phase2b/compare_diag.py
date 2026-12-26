import json, sys, collections
def load(p): return [json.loads(l) for l in open(p)]
def summ(rows, cases=None):
    S = [r for r in rows if r["case_supported"] and (cases is None or r["case"] in cases)]; by = collections.defaultdict(list)
    for r in S: by[r["case"]].append(r)
    full = sum(1 for rs in by.values() if all(x["result"] == "correct" for x in rs) and len(rs) == 8)
    return {"targets": len(S), "correct": sum(r["result"] == "correct" for r in S), "wrong": sum(r["result"] == "wrong" for r in S), "abstain": sum(r["result"] == "abstain" for r in S), "workflows": len(by), "workflows_all_targets_correct": full}
if __name__ == "__main__":
    rs = [load(p) for p in sys.argv[1:]]; common = set.intersection(*[{r["case"] for r in x} for x in rs])
    cs = {c for c in common if all(sum(1 for r in x if r["case"] == c) == 8 for x in rs)}
    for p, x in zip(sys.argv[1:], rs): print(p.split("/")[-1], summ(x, cs))

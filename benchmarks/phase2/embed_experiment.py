"""Experiment: do lightweight semantic embeddings (nomic-embed-text via Ollama) add coverage beyond lexical+structural T2? Offline over dev cases:
for each expect-resolve field/action case, rank the actionable compatible candidates by (a) T2 score, (b) embedding cosine to the spec text, (c) T2 + embedding blend, and report top-1 accuracy and latency.
Truth is read from the oracle (data-a tokens) after observation. No production code path depends on this."""
import asyncio, json, math, os, pathlib, sys, time
ROOT = pathlib.Path(__file__).resolve().parents[2]; sys.path.insert(0, str(ROOT / "src")); sys.path.insert(0, str(ROOT / "benchmarks/phase2"))
os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".browsers"))
import httpx
from playwright.async_api import async_playwright
from corpus import make_cases
from harness import Server
from variants import Variant, build
from pilot.resolution.deterministic import actionable, role_compatible, score_candidate, weights_for, refs, cand_texts
from pilot.resolution.models import TargetSpec
from pilot.resolution.observe import observe


async def emb(cl, texts):
    t0 = time.perf_counter(); r = await cl.post("http://127.0.0.1:11434/api/embed", json={"model": "nomic-embed-text:v1.5", "input": texts, "options": {"num_gpu": 0}}); ms = (time.perf_counter() - t0) * 1000
    return r.json()["embeddings"], ms


cos = lambda a, b: sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


async def main():
    split = sys.argv[1] if len(sys.argv) > 1 else "dev"; srv = Server(); srv.start(); cases = [c for c in make_cases(split) if "resolve" in c["expect"] and c["kind"] in ("field", "action") and c["category"] in ("relabel", "action_relabel", "combined", "association", "container", "layout", "delayed", "adversarial")]
    res = {"n": 0, "t2": 0, "emb": 0, "blend": 0, "t2_or_emb_top3": 0, "lat_ms": []}; per = {}
    async with async_playwright() as pw, httpx.AsyncClient(timeout=30) as cl:
        b = await pw.chromium.launch()
        for c in cases:
            vd = dict(c["variant"]); vd["label_mode"] = dict(vd["label_mode"]); vd["actions_present"] = tuple(vd["actions_present"]); vd["missing"] = tuple(vd["missing"]); h, o = build(Variant(**vd)); u = srv.register(c["id"], h, o)
            p = await b.new_page(); await p.goto(u); await p.wait_for_timeout(1400 if c["variant"]["delay_ms"] else 150)
            spec = TargetSpec(**{k: v for k, v in c["spec"].items() if k != "disable_target"}); obs = await observe(p)
            tm = {x.cid: o.tok.get(await p.locator(f'[data-pilot-c="{obs.nonce}:{x.cid}"]').get_attribute("data-a"), "?") for x in obs.candidates}
            pool = [x for x in obs.candidates if role_compatible(spec, x) and actionable(spec, x, obs)]
            if not pool: await p.close(); continue
            w = weights_for(spec, obs); t2 = {x.cid: score_candidate(spec, x, w).score for x in pool}
            q = f"{spec.field or ''} {spec.purpose}".strip(); texts = [q] + [" / ".join(cand_texts(x)[:2]) or x.role for x in pool]
            E, ms = await emb(cl, ["search_query: " + texts[0]] + ["search_document: " + t for t in texts[1:]]); sims = {x.cid: cos(E[0], E[i + 1]) for i, x in enumerate(pool)}
            want = c["expect"]["resolve"]; top = lambda d: max(d, key=d.get); rank = sorted(sims, key=lambda k: -sims[k])
            blend = {k: 0.6 * t2[k] + 0.4 * (sims[k] - min(sims.values())) / (max(sims.values()) - min(sims.values()) + 1e-9) for k in t2}
            res["n"] += 1; res["t2"] += tm[top(t2)] == want; res["emb"] += tm[top(sims)] == want; res["blend"] += tm[top(blend)] == want; res["t2_or_emb_top3"] += any(tm[k] == want for k in rank[:3]); res["lat_ms"].append(ms)
            cat = per.setdefault(c["category"], {"n": 0, "t2": 0, "emb": 0, "blend": 0}); cat["n"] += 1; cat["t2"] += tm[top(t2)] == want; cat["emb"] += tm[top(sims)] == want; cat["blend"] += tm[top(blend)] == want
            await p.close()
        await b.close()
    lat = sorted(res.pop("lat_ms")); res["embed_latency_ms_p50"] = round(lat[len(lat) // 2], 1); res["embed_latency_ms_p95"] = round(lat[int(len(lat) * .95) - 1], 1); res["per_category"] = per
    sys.path.insert(0, str(ROOT / "benchmarks")); import guard; out = guard.check(pathlib.Path(os.environ.get("PILOT_ARTIFACT_DIR", "artifacts/phase2b")) / f"embedding_experiment_{split}.json"); out.write_text(json.dumps(res, indent=1)); print(json.dumps(res, indent=1)); srv.stop()
asyncio.run(main())

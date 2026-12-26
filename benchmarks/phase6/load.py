"""Latency, throughput and sustained load on the local stack, with every result checked against what the applications persisted.
No approval policy is enabled: these measure execution, not how fast a person answers. usage: load.py [latency] [throughput] [sustained] [--minutes 60] [--workers 1,2,4]"""
from __future__ import annotations

import argparse
import json
import pathlib
import statistics
import subprocess
import sys
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / p) for p in ("benchmarks/phase6", "benchmarks", "benchmarks/phase4", "benchmarks/phase5", "sandbox/common", "scripts", "src")]
import adversarial as X  # noqa: E402
import artifacts as A  # noqa: E402
import resource_supervisor as rs  # noqa: E402
import run_guard as G  # noqa: E402
import run_blind as B  # noqa: E402
import run_supplier as P5  # noqa: E402
from run_oversight import psql  # noqa: E402

MAKE = {"register_customer": lambda i: X.cust(3000 + i), "sync_fulfillment": lambda i: X.order(30000 + i), "register_supplier": lambda i: X.sup(3000 + i)}
SAMPLE_S = 30
BROWSERS = ("import os;n=0\nfor p in os.listdir('/proc'):\n  if p.isdigit():\n    try: c=open('/proc/'+p+'/cmdline','rb').read()\n    except OSError: continue\n"
            "    n+=b'chrom' in c or b'headless_shell' in c\nprint(n)")


def pct(values: list[float]) -> dict:
    v = sorted(values)
    q = lambda f: round(v[min(len(v) - 1, int(f * len(v)))], 3)
    return {"n": len(v), "median": round(statistics.median(v), 3), "p95": q(0.95), "max": round(v[-1], 3)} if v else {"n": 0}


def workers(n: int) -> None:
    P5.dc("up", "-d", "--no-deps", "--scale", f"worker={n}", "worker")
    time.sleep(8)


def sample() -> dict:
    out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}"], capture_output=True, text=True).stdout
    mem, browsers = {}, {}
    for line in out.splitlines():
        name, used = line.split("\t")
        if not name.startswith("pilot_p1-"): continue
        figure = used.split("/")[0].strip()
        for unit, factor in (("GiB", 1024), ("MiB", 1), ("KiB", 1 / 1024)):
            if figure.endswith(unit): mem[name] = round(float(figure[: -len(unit)]) * factor, 1); break
        if "-worker-" in name:
            r = subprocess.run(["docker", "exec", name, "python", "-c", BROWSERS], capture_output=True, text=True)
            browsers[name] = int(r.stdout.strip() or -1)
    return {"t": round(time.time(), 1), "mem_mib": mem, "browser_processes": browsers,
            "db_connections": int(psql("select count(*) from pg_stat_activity where datname='pilot'")),
            "db_bytes": int(psql("select pg_database_size('pilot')"))}


class Sampler(threading.Thread):
    def __init__(self, run: A.Run):
        super().__init__(daemon=True)
        self.run_, self.stop_, self.rows, self.tag = run, threading.Event(), [], "idle"

    def run(self) -> None:
        while not self.stop_.is_set():
            try:
                row = sample() | {"phase": self.tag, "n": len(self.rows)}
                self.rows.append(row); self.run_.append_row("samples.jsonl", row, key="n")
            except Exception as e:                                  # a missed sample is noted, it does not stop the load
                print("sample failed:", type(e).__name__, e, flush=True)
            self.stop_.wait(SAMPLE_S)


class Load(X.Suite):
    def timings(self, eids: list[str]) -> list[dict]:
        sql = ("select coalesce(json_agg(json_build_object('id', id::text, 'state', state, 'workflow', workflow_id, "
               "'total', extract(epoch from finished_at - created_at), 'queued', extract(epoch from first_claimed_at - created_at), "
               "'running', extract(epoch from finished_at - first_claimed_at), 'created', extract(epoch from created_at), 'finished', extract(epoch from finished_at))), '[]') "
               f"from executions where id = any('{{{','.join(eids)}}}'::uuid[])")
        return json.loads(psql(sql))

    def verify(self, batch: list[dict]) -> list[str]:
        """Records whose persisted state is not exactly one complete registration or fulfilment."""
        ex, wrong = B.export(), []
        for c in batch:
            ref = B.S.identifier(c)
            if c["workflow"] == "register_supplier":
                p, done, rid = self.registered(ex, ref)
                ok = p == 1 and done == 1 and bool(rid) and len(X.rows(ex, "supplier_portal.documents", ref)) == 3
            elif c["workflow"] == "register_customer":
                portal = X.rows(ex, "portal.customers", ref)
                ok = len(portal) == 1 and X.rows(ex, "crm.customers", ref)[0]["external_ref"] == portal[0]["registration_id"]
            else:
                o = X.rows(ex, "oms.orders", ref)[0]
                ok = o["sync_status"] == "SYNCED" and o["version"] == 2 and bool(X.rows(ex, "warehouse.shipments", ref)[0]["ack"])
            if not ok: wrong.append(ref)
        return wrong

    def batch(self, start: int, each: int) -> list[dict]:
        return [MAKE[w](start + i) for i in range(each) for w in MAKE]

    def burst(self, batch: list[dict], tag: str) -> dict:
        B.load(batch)
        ids = [self.submit(c) for c in batch]
        got = self.wait(ids, seconds=1800)
        if stuck := [e for e, g in got.items() if g["state"] not in X.FINISHED]:
            raise G.RunInvalid(f"burst {tag}: {len(stuck)} of {len(ids)} executions timed out")
        t = self.timings(ids)
        done = [x for x in t if x["finished"]]
        span = max(x["finished"] for x in done) - min(x["created"] for x in t)
        wrong = self.verify(batch)
        row = {"tag": tag, "executions": len(ids), "succeeded": sum(x["state"] == "SUCCEEDED" for x in t), "wrong_persisted_state": wrong, "seconds": round(span, 1),
               "per_minute": round(60 * len(done) / span, 1), "running_s": pct([x["running"] for x in done]), "total_s": pct([x["total"] for x in done])}
        self.run.append_row("bursts.jsonl", row, key="tag")
        print(row, flush=True)
        return row

    def latency(self) -> None:
        workers(1)
        out = {}
        for wf, make in MAKE.items():
            batch = [make(100 + i) for i in range(30)]
            B.load(batch)
            ids = []
            for c in batch:                                            # one at a time: the queue is empty when each is submitted
                ids.append(self.submit(c)); self.wait(ids[-1:], seconds=120)
            t = self.timings(ids)
            out[wf] = {k: pct([x[k] for x in t]) for k in ("queued", "running", "total")} | {"succeeded": sum(x["state"] == "SUCCEEDED" for x in t), "wrong": self.verify(batch)}
            print(wf, out[wf], flush=True)
        self.run.write_json("latency.json", out)

    def throughput(self, counts: list[int]) -> None:
        for n in counts:
            self.watch.admit()
            workers(n); self.sampler.tag = f"workers={n}"
            self.burst(self.batch(200, 40), f"workers={n}")
        workers(1)

    def sustained(self, minutes: float, n: int) -> None:
        workers(n); self.sampler.tag = f"sustained workers={n}"
        end, k = time.time() + minutes * 60, 0
        while time.time() < end:
            self.watch.admit()
            self.burst(self.batch(300 + (k % 10) * 20, 20), f"sustained-{k:03d}"); k += 1
        self.sampler.tag = "after"
        time.sleep(90)
        workers(1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("phases", nargs="*"); ap.add_argument("--minutes", type=float, default=60); ap.add_argument("--workers", default="1,2,4"); ap.add_argument("--sustain-workers", type=int, default=2)
    ap.add_argument("--name", default="load")
    a = ap.parse_args()
    phases = a.phases or ["latency", "throughput", "sustained"]
    watch = rs.Supervisor(on_breach=rs.stop_pilot_worker); watch.admit(start=True)
    run = A.Run.create("phase6", a.name, meta={"phases": phases, "minutes": a.minutes, "workers": a.workers, "sustain_workers": a.sustain_workers, "target": "local pilot_p1 only"})
    s = Load(run, watch)
    s.sampler = Sampler(run)
    try:
        with rs.guarded(watch, run):
            P5.worker(); s.policy(False); B.Runner.release_holders(s)
            s.sampler.start()
            if "latency" in phases: s.sampler.tag = "latency"; s.latency()
            if "throughput" in phases: s.throughput([int(x) for x in a.workers.split(",")])
            if "sustained" in phases: s.sustained(a.minutes, a.sustain_workers)
    finally:
        s.sampler.stop_.set()
        if not watch.breached: workers(1); P5.worker()
        run.write_json("summary.json", {"resources": watch.report(), "samples": len(s.sampler.rows)})
        run.finalize()
        print("run", run.dir)


if __name__ == "__main__":
    main()

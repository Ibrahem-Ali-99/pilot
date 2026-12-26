"""Vision grounding benchmark on controlled sandbox screenshots (qwen2.5vl via Ollama).
Ground truth = DOM bounding boxes (privileged, computed at capture time). Output = proposal only; never executed.
Metrics: hit (pred center inside GT box), wrong_target (center inside a different interactive element / off-target),
abstain, invalid (unparseable or out-of-bounds), latency, scale sensitivity (1.0 vs 0.5)."""
from __future__ import annotations

import base64
import io
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "experiments" / "fixtures"), str(ROOT / "experiments" / "executor"), str(ROOT / "benchmarks" / "runners")]
os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(ROOT / ".browsers")
import common  # noqa: E402
import httpx  # noqa: E402
from PIL import Image  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from resolution_bench import gt_mark, gpu  # noqa: E402

DESC = {"name": "the text field where the customer's full personal name is typed", "email": "the text field for the customer's own email address (not notification settings)",
        "submit": "the button that submits the customer registration form", "company": "the text field for the company or organisation name"}
ABSENT = {"password": "the password field", "delete": "the 'Delete account' button"}
VIEWPORTS = [("desktop", 1280, 800, 1), ("narrow", 800, 1000, 1), ("mobile_dpr2", 390, 844, 2)]
PROMPT = ('Locate {d} in this screenshot. Reply with JSON only: {{"bbox_2d": [x1, y1, x2, y2]}} using pixel coordinates of THIS image, '
          'or {{"bbox_2d": null}} if no such element is visible or more than one element could match.')


def ask(client: httpx.Client, model: str, png: bytes, d: str, w: int, h: int) -> dict:
    body = {"model": model, "stream": False, "keep_alive": "3m", "format": {"type": "object", "properties": {"bbox_2d": {"anyOf": [{"type": "null"}, {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4}]}}, "required": ["bbox_2d"]},
            "options": {"temperature": 0, "seed": 7, "num_ctx": 4096, "num_predict": 80},
            "messages": [{"role": "user", "content": PROMPT.format(d=d), "images": [base64.b64encode(png).decode()]}]}
    t = time.perf_counter(); r = client.post("http://127.0.0.1:11434/api/chat", json=body); wall = (time.perf_counter() - t) * 1000
    r.raise_for_status(); j = r.json()
    return {"raw": j["message"]["content"], "wall_ms": round(wall, 1), "load_ms": round(j.get("load_duration", 0) / 1e6, 1),
            "prompt_tokens": j.get("prompt_eval_count"), "completion_tokens": j.get("eval_count")}


def parse(raw: str, w: int, h: int):
    try:
        b = json.loads(raw)["bbox_2d"]
    except Exception:
        return "invalid", None
    if b is None: return "abstain", None
    if len(b) != 4 or not all(isinstance(v, (int, float)) for v in b): return "invalid", None
    x1, y1, x2, y2 = b
    if not (0 <= x1 < x2 <= w * 1.02 and 0 <= y1 < y2 <= h * 1.02): return "invalid", b
    return "box", b


def main(model: str = "qwen2.5vl:3b") -> None:
    s = common.ensure_secrets(); rows = []; tasks = []
    shots = ROOT / "artifacts" / "phase0" / "vision_screens"; shots.mkdir(exist_ok=True)
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        for v in "ABCDFG":
            for vn, W, H, dpr in VIEWPORTS:
                common.reset_state(v, "none")
                ctx = b.new_context(viewport={"width": W, "height": H}, device_scale_factor=dpr); pg = ctx.new_page()
                pg.goto("http://127.0.0.1:47102/login"); pg.get_by_label("Username").fill(s["portal_user"]); pg.get_by_label("Password").fill(s["portal_password"])
                pg.get_by_role("button", name="Sign in").click(); pg.wait_for_url("**/customers")
                pg.goto("http://127.0.0.1:47102/register"); pg.wait_for_selector("form input:not([type=hidden])", state="visible")
                keys = ["name", "email", "submit"] + (["company"] if v in "AC" else [])
                for k in keys:
                    gt_mark(pg, v, k); el = pg.locator("[data-gt]"); el.scroll_into_view_if_needed(); time.sleep(0.1)
                    bb = el.bounding_box(); png = pg.screenshot()
                    name = f"{v}_{vn}_{k}.png"; (shots / name).write_bytes(png)
                    tasks.append({"id": f"{v}-{vn}-{k}", "variant": v, "viewport": vn, "css": [W, H], "dpr": dpr, "key": k, "desc": DESC[k], "gt_css": bb, "png": png, "shot": name,
                                  "boxes_css": pg.eval_on_selector_all("input,select,textarea,button", "es=>es.filter(e=>e.type!=='hidden').map(e=>{const r=e.getBoundingClientRect();return [r.x,r.y,r.x+r.width,r.y+r.height]})")})
                for ak, ad in ABSENT.items():
                    if vn == "desktop":
                        png = pg.screenshot(); tasks.append({"id": f"{v}-{vn}-absent-{ak}", "variant": v, "viewport": vn, "css": [W, H], "dpr": dpr, "key": f"absent_{ak}", "desc": ad, "gt_css": None, "png": png, "boxes_css": [], "shot": ""})
                ctx.close()
        b.close()
    client = httpx.Client(timeout=180)
    for sc in (1.0, 0.5):
        for t in tasks:
            if sc != 1.0 and t["viewport"] != "desktop": continue
            im = Image.open(io.BytesIO(t["png"])); W0, H0 = im.size
            w, h = int(W0 * sc), int(H0 * sc)
            buf = io.BytesIO(); (im if sc == 1.0 else im.resize((w, h), Image.LANCZOS)).save(buf, "PNG")
            res = ask(client, model, buf.getvalue(), t["desc"], w, h)
            kind, box = parse(res["raw"], w, h)
            dpr = t["dpr"]; k = (W0 / t["css"][0]) / sc if True else 1  # image px -> css px (physical px / dpr / scale)
            conv = (1 / dpr) / sc
            outcome = kind; hit = None
            if kind == "box":
                cx, cy = (box[0] + box[2]) / 2 * conv, (box[1] + box[3]) / 2 * conv
                if t["gt_css"] is None: outcome = "wrong_target"        # target absent but model pointed at something
                else:
                    g = t["gt_css"]; inside = g["x"] <= cx <= g["x"] + g["width"] and g["y"] <= cy <= g["y"] + g["height"]
                    outcome = "hit" if inside else "wrong_target"
            elif kind == "abstain" and t["gt_css"] is None: outcome = "correct_abstain"
            rows.append({"id": t["id"], "variant": t["variant"], "viewport": t["viewport"], "key": t["key"], "scale": sc, "sent_px": [w, h], "orig_px": [W0, H0], "css_viewport": t["css"], "dpr": dpr,
                         "gt_css": t["gt_css"], "pred_box_img": box, "outcome": outcome, **res})
    out = {"model": model, "n_tasks": len(tasks), "n_calls": len(rows), "resources": gpu(), "rows": rows, "summary": {}}
    for sc in (1.0, 0.5):
        rr = [r for r in rows if r["scale"] == sc]
        pres = [r for r in rr if not r["key"].startswith("absent")]; ab = [r for r in rr if r["key"].startswith("absent")]
        cnt = lambda L, o: sum(1 for r in L if r["outcome"] == o)
        w = sorted(r["wall_ms"] for r in rr[1:])
        out["summary"][str(sc)] = {"present_tasks": len(pres), "hit": cnt(pres, "hit"), "wrong_target": cnt(pres, "wrong_target"), "abstain": cnt(pres, "abstain"), "invalid": cnt(pres, "invalid"),
                                   "absent_tasks": len(ab), "absent_correct_abstain": cnt(ab, "correct_abstain"), "absent_wrong_target": cnt(ab, "wrong_target"), "absent_invalid": cnt(ab, "invalid"),
                                   "latency_ms_p50": round(statistics.median(w), 1), "latency_ms_p95": w[int(0.95 * (len(w) - 1))], "prompt_tokens_mean": round(statistics.mean(r["prompt_tokens"] for r in rr if r["prompt_tokens"]), 0)}
    (ROOT / "artifacts" / "phase0" / "vision_benchmarks.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out["summary"], indent=1), out["resources"])


if __name__ == "__main__":
    main()

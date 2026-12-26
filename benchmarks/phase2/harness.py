"""Local oracle server for Phase 2 benchmarks (loopback only, synthetic pages). Truth = recorded effects keyed by opaque per-page tokens."""
from __future__ import annotations

import threading, time
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

PORT = 47291
PAGES: dict[str, tuple[str, object]] = {}
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/p/{key}", response_class=HTMLResponse)
def page(key: str):
    return HTMLResponse(PAGES[key][0]) if key in PAGES else HTMLResponse("gone", status_code=404)


@app.post("/rec")
async def rec(request: Request):
    j = await request.json(); key = (request.headers.get("referer") or "").rsplit("/p/", 1)[-1].split("?")[0]
    if key in PAGES:
        o = PAGES[key][1]; logical = o.tok.get(j.get("t"), "?")
        o.events.append({"k": j.get("k"), "logical": logical, "v": j.get("v", ""), "t": time.time()})
        if j.get("k") == "click" and logical == "action:submit" and j.get("form") is not None:      # the page's real 'register' effect: a record is created from the submitted form
            vals = {o.tok.get(tk, "?").split(":", 1)[-1]: val for tk, val in j["form"].items() if o.tok.get(tk, "").startswith("field:")}
            if not hasattr(o, "records"): o.records = []
            o.records.append(vals)
    return JSONResponse({"ok": True})


class Server:
    def __init__(self): self.srv = None; self.th = None
    def start(self):
        cfg = uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="error"); self.srv = uvicorn.Server(cfg)
        self.th = threading.Thread(target=self.srv.run, daemon=True); self.th.start()
        for _ in range(100):
            if self.srv.started: return
            time.sleep(0.05)
    def stop(self): self.srv.should_exit = True; self.th.join(timeout=5)
    @staticmethod
    def register(key: str, html: str, oracle) -> str: PAGES[key] = (html, oracle); return f"http://127.0.0.1:{PORT}/p/{key}"

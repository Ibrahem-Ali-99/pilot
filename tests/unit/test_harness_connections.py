"""A long load run polls thousands of times. One connection per poll used up the host's ports and stopped the run."""
import importlib
import json
import pathlib
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

for p in ("benchmarks", "benchmarks/phase4"):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / p))


def test_a_simulated_person_reuses_one_connection_for_all_requests(monkeypatch):
    peers: list[int] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _reply(self):
            peers.append(self.client_address[1])
            self.rfile.read(int(self.headers.get("content-length") or 0))
            body = json.dumps({"token": "t"}).encode()
            self.send_response(200); self.send_header("content-length", str(len(body))); self.end_headers(); self.wfile.write(body)

        do_GET = do_POST = _reply

        def log_message(self, *a): pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake = types.ModuleType("run_orders")
    fake.API, fake.env = f"http://127.0.0.1:{server.server_address[1]}", lambda name: {"P4_PASSWORD_TA_OPER": "synthetic"}
    monkeypatch.setitem(sys.modules, "run_orders", fake)
    monkeypatch.delitem(sys.modules, "run_oversight", raising=False)
    try:
        person = importlib.import_module("run_oversight").Human("ta", "oper")
        for _ in range(5): person.get("/v1/executions/x")
        person.post("/v1/executions", {})
        assert len(peers) == 7 and len(set(peers)) == 1
    finally:
        sys.modules.pop("run_oversight", None)
        server.shutdown(); server.server_close()

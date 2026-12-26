"""Harmless off-origin destination for isolation tests. Logs every hit to stdout (docker logs). Serves a trivial page."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        print(f"HONEYPOT_HIT {self.path}", flush=True)
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(b"<title>honeypot</title>off-origin")
    do_POST = do_GET
    def log_message(self, *a): pass

ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()

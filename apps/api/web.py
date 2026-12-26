"""Serves the built web interface (web/ -> Vite build) from the API's own origin, so no cross-origin access is ever needed."""
from __future__ import annotations

import os
import pathlib

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
                               "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
DEFAULT_DIR = pathlib.Path(os.environ.get("PILOT_WEB_DIR", "/app/web_dist"))


def mount_web(app: FastAPI, directory: pathlib.Path = DEFAULT_DIR) -> None:
    if not (directory / "index.html").is_file():
        return                      # an installation without a built interface is still a working API

    @app.middleware("http")
    async def web_headers(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/app"):
            response.headers.update(HEADERS)
        return response

    @app.get("/", include_in_schema=False)
    async def home():
        return RedirectResponse("/app/")

    app.mount("/app", StaticFiles(directory=directory, html=True), name="web")

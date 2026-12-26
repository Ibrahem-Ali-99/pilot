"""Deterministic API executor (HTTPX). No generic request node: only connection-bound, method-restricted, typed requests."""
from __future__ import annotations

from pathlib import Path
import os
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from pilot.core.errors import ErrorCategory as EC, PilotError
from pilot.workflows.conditions import resolve
from pilot.workflows.models import ApiRequestStep

PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")
SAFE_PARAM = re.compile(r"^[A-Za-z0-9._\-]{1,64}$")
TYPE_CHECK: dict[str, type | tuple[type, ...]] = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list}


@dataclass(frozen=True)
class ConnectionInfo:
    name: str
    kind: str
    base_origin: str
    allowed_methods: tuple[str, ...]
    secret_refs: dict
    connector: str = "unassigned"
    version: int = 1


SECRET_FILE = re.compile(r"[A-Z][A-Z0-9_]{0,40}")


def secret(name: str) -> str:
    """A file in PILOT_SECRETS_DIR wins over the environment and is read on every use, so rotating it needs no restart."""
    d = os.environ.get("PILOT_SECRETS_DIR")
    v: str | None
    if d and SECRET_FILE.fullmatch(name) and (f := Path(d) / name).is_file(): v = f.read_text(encoding="utf-8").strip()
    else: v = os.environ.get(f"SECRET_{name}")
    if not v: raise PilotError(EC.AUTHENTICATION, f"secret reference {name} is not available to this worker")
    return v


class HttpExecutor:
    def __init__(self, *, max_bytes: int = 1_048_576, client: httpx.AsyncClient | None = None):
        self.max_bytes = max_bytes
        self._client = client or httpx.AsyncClient(follow_redirects=False, trust_env=False, limits=httpx.Limits(max_connections=8))

    async def close(self): await self._client.aclose()

    @property
    def client(self) -> httpx.AsyncClient: return self._client

    def build_url(self, conn: ConnectionInfo, step: ApiRequestStep, ctx: dict) -> str:
        names = PLACEHOLDER.findall(step.path)
        if set(names) != set(step.path_params): raise PilotError(EC.VALIDATION, "path placeholders and path_params differ")
        path = step.path
        for n in names:
            v = str(resolve(step.path_params[n], ctx))
            if not SAFE_PARAM.match(v) or v in (".", ".."): raise PilotError(EC.VALIDATION, f"unsafe path parameter {n}")
            path = path.replace("{" + n + "}", quote(v, safe=""))
        return conn.base_origin + path

    async def fetch_document(self, conn: ConnectionInfo, path: str, params: dict[str, str], *, max_bytes: int, timeout_s: float) -> bytes:
        """GET one document from the connection's origin into memory. Same path safety as requests; bounded size; redirects refused."""
        if "GET" not in conn.allowed_methods: raise PilotError(EC.POLICY_BLOCKED, f"GET not allowed on connection {conn.name}")
        if set(PLACEHOLDER.findall(path)) != set(params): raise PilotError(EC.VALIDATION, "path placeholders and parameters differ")
        for n, v in params.items():
            if not SAFE_PARAM.match(v) or v in (".", ".."): raise PilotError(EC.VALIDATION, f"unsafe path parameter {n}")
            path = path.replace("{" + n + "}", quote(v, safe=""))
        headers = {"Authorization": "Bearer " + secret(conn.secret_refs["bearer"])} if "bearer" in conn.secret_refs else {}
        raw = bytearray()
        try:
            async with self._client.stream("GET", conn.base_origin + path, headers=headers, timeout=httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))) as resp:
                status = resp.status_code
                if status == 200:
                    async for chunk in resp.aiter_bytes():
                        raw += chunk
                        if len(raw) > max_bytes: raise PilotError(EC.VALIDATION, "document exceeds the size limit")
        except httpx.ConnectError as e: raise PilotError(EC.NETWORK, type(e).__name__, mutation_possible=False) from None
        except httpx.TransportError as e: raise PilotError(EC.TRANSIENT, type(e).__name__, mutation_possible=False) from None
        if status == 200: return bytes(raw)
        if status == 401: raise PilotError(EC.AUTHENTICATION, "401")
        if status == 403: raise PilotError(EC.AUTHORIZATION, "403")
        if status == 429 or status >= 500: raise PilotError(EC.TRANSIENT, f"{status}")
        raise PilotError(EC.VALIDATION, f"document is not available ({status})")

    async def execute(self, conn: ConnectionInfo, step: ApiRequestStep, ctx: dict, timeout_s: float) -> dict:
        if step.method not in conn.allowed_methods: raise PilotError(EC.POLICY_BLOCKED, f"{step.method} not allowed on connection {conn.name}")
        url = self.build_url(conn, step, ctx)
        sp, base = urlsplit(url), urlsplit(conn.base_origin)
        if (sp.scheme, sp.netloc) != (base.scheme, base.netloc): raise PilotError(EC.POLICY_BLOCKED, "origin mismatch")
        headers = {"Accept": "application/json"}
        if "bearer" in conn.secret_refs: headers["Authorization"] = "Bearer " + secret(conn.secret_refs["bearer"])
        if step.idempotency.strategy == "header_key" and step.idempotency.header_name:
            if step.idempotency.business_key is None: raise PilotError(EC.VALIDATION, "header_key idempotency needs a business key")
            headers[step.idempotency.header_name] = str(resolve(step.idempotency.business_key, ctx))
        body = {k: resolve(v, ctx) for k, v in step.json_body.items()} if step.json_body else None
        query = {k: resolve(v, ctx) for k, v in step.query.items()} or None
        mutating = step.method != "GET"
        t = httpx.Timeout(timeout_s, connect=min(5.0, timeout_s))
        try:
            async with self._client.stream(step.method, url, headers=headers, json=body, params=query, timeout=t) as resp:
                raw = bytearray()
                async for chunk in resp.aiter_bytes():
                    raw += chunk
                    if len(raw) > self.max_bytes: raise PilotError(EC.INVALID_RESPONSE, "response exceeds size bound", mutation_possible=mutating)
                status = resp.status_code
        except PilotError: raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
            raise PilotError(EC.NETWORK, f"{type(e).__name__}", mutation_possible=False) from None            # request never reached the server
        except httpx.TimeoutException as e:
            raise PilotError(EC.UNCERTAIN_OUTCOME if mutating else EC.TRANSIENT, f"{type(e).__name__}", mutation_possible=mutating) from None
        except httpx.TransportError as e:
            raise PilotError(EC.UNCERTAIN_OUTCOME if mutating else EC.TRANSIENT, f"{type(e).__name__}", mutation_possible=mutating) from None
        return self._classify(step, status, bytes(raw), mutating)

    def _classify(self, step: ApiRequestStep, status: int, raw: bytes, mutating: bool) -> dict:
        if 300 <= status < 400: raise PilotError(EC.POLICY_BLOCKED, f"redirect {status} not followed", mutation_possible=mutating)
        if status not in step.expect_status:
            if status == 401: raise PilotError(EC.AUTHENTICATION, "401")
            if status == 403: raise PilotError(EC.AUTHORIZATION, "403")
            if status == 429: raise PilotError(EC.RATE_LIMITED, "429")
            if status == 409: raise PilotError(EC.CONFLICT, "409 conflict")
            if status in (404, 410) and not mutating: raise PilotError(EC.VALIDATION, f"{status} not found")
            if status in (400, 404, 405, 410, 422): raise PilotError(EC.REJECTED if mutating else EC.INVALID_RESPONSE, f"{status}")
            if status in (502, 503): raise PilotError(EC.TRANSIENT, f"{status}", mutation_possible=mutating)
            if status == 504 or status >= 500: raise PilotError(EC.UNCERTAIN_OUTCOME if mutating else EC.TRANSIENT, f"{status}", mutation_possible=mutating)
            raise PilotError(EC.INVALID_RESPONSE, f"unexpected status {status}", mutation_possible=mutating)
        try:
            import json
            data = json.loads(raw.decode() or "null")
        except Exception:
            raise PilotError(EC.INVALID_RESPONSE, "non-JSON response", mutation_possible=mutating) from None
        if step.response_fields:
            if not isinstance(data, dict): raise PilotError(EC.INVALID_RESPONSE, "expected object", mutation_possible=mutating)
            for k, t in step.response_fields.items():
                v = data.get(k)
                if v is None or not isinstance(v, TYPE_CHECK[t]) or (t != "boolean" and isinstance(v, bool)):
                    if k in data and data[k] is None and False: continue
                    raise PilotError(EC.INVALID_RESPONSE, f"response field {k} missing or wrong type", mutation_possible=mutating)
        out: dict[str, Any] = {}
        for name, key in step.output_map.items():
            if key == "*": out[name] = data
            elif isinstance(data, dict) and key in data: out[name] = data[key]
            else: out[name] = None
        out["_status"] = status
        return out

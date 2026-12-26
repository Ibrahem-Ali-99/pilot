"""Operator CLI for mapping requests and mappings. Authenticates with PILOT_API_KEY (never passed on the command line).

  python scripts/pilot_mappings.py requests [--status OPEN]      list unresolved mappings
  python scripts/pilot_mappings.py show REQUEST_ID               candidates and why each may / may not be mapped
  python scripts/pilot_mappings.py propose REQUEST_ID INDEX
  python scripts/pilot_mappings.py confirm MAPPING_ID [--supersede]
  python scripts/pilot_mappings.py reject MAPPING_ID | revoke MAPPING_ID | history MAPPING_ID | list [--status ACTIVE]"""
from __future__ import annotations

import argparse
import json
import os
import sys

import httpx


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["requests", "show", "propose", "confirm", "reject", "revoke", "history", "list"])
    ap.add_argument("id", nargs="?"); ap.add_argument("index", nargs="?", type=int); ap.add_argument("--status"); ap.add_argument("--supersede", action="store_true")
    ap.add_argument("--api", default=os.environ.get("PILOT_API_URL", "http://127.0.0.1:47200"))
    a = ap.parse_args()
    key = os.environ.get("PILOT_API_KEY")
    if not key: print("set PILOT_API_KEY", file=sys.stderr); return 2
    if a.command not in ("requests", "list") and not a.id: ap.error("an id is required")
    if a.command == "propose" and a.index is None: ap.error("a candidate index is required")
    c = httpx.Client(base_url=a.api, headers={"Authorization": f"Bearer {key}"}, timeout=30)
    params = {"status": a.status} if a.status else {}
    if a.command == "requests":
        r = c.get("/v1/mapping-requests", params=params)
        if r.is_success:
            for x in r.json(): print(f"{x['id']}  {x['status']:<9} {x['consequence']:<13} {x['workflow_id']}/{x['step_id']}  {x['canonical_field']} ({x['action']})  - {x['reason']}")
            return 0
    elif a.command == "show":
        r = c.get(f"/v1/mapping-requests/{a.id}")
        if r.is_success:
            x = r.json(); print(f"{x['canonical_field']} ({x['action']}, {x['consequence']}) on {x['connection']}: {x['reason']}")
            for k in x["candidates"]: print(f"  [{k['index']}] {k['label']!r}  {k['descriptor']['role']}/{k['descriptor']['input_type'] or '-'}  section={k['section']!r}" + (f"  REFUSED: {k['refused']}" if k["refused"] else ""))
            return 0
    elif a.command == "propose": r = c.post(f"/v1/mapping-requests/{a.id}/propose", json={"candidate": a.index})
    elif a.command == "confirm": r = c.post(f"/v1/mappings/{a.id}/confirm", json={"supersede": a.supersede})
    elif a.command in ("reject", "revoke"): r = c.post(f"/v1/mappings/{a.id}/{a.command}")
    elif a.command == "history": r = c.get(f"/v1/mappings/{a.id}/history")
    else: r = c.get("/v1/mappings", params=params)
    if not r.is_success: print(f"error {r.status_code}: {r.text[:300]}", file=sys.stderr); return 1
    print(json.dumps(r.json(), indent=1)); return 0


if __name__ == "__main__":
    sys.exit(main())

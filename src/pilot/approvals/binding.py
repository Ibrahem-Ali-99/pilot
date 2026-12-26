"""Canonical digest of ONE business operation. An approval authorises that digest and nothing else."""
from __future__ import annotations

import hashlib
import json
from typing import Any


def digest(*, tenant: str, workflow_version: str, execution: str, step: str, operation: str, connector: str, connection: str, connection_version: int,
           business_key: str, payload: Any, mappings: list, policy: dict) -> str:
    doc = dict(tenant=tenant, workflow_version=workflow_version, execution=execution, step=step, operation=operation, connector=connector, connection=connection,
               connection_version=connection_version, business_key=business_key, payload=payload, mappings=mappings, policy=policy)
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()

from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.environ["DATABASE_URL"])
    lease_seconds: float = float(os.environ.get("PILOT_LEASE_SECONDS", "15"))
    heartbeat_seconds: float = float(os.environ.get("PILOT_HEARTBEAT_SECONDS", "4"))
    poll_seconds: float = float(os.environ.get("PILOT_POLL_SECONDS", "0.5"))
    worker_concurrency: int = int(os.environ.get("PILOT_WORKER_CONCURRENCY", "1"))   # bounded Chromium concurrency
    max_response_bytes: int = int(os.environ.get("PILOT_MAX_RESPONSE_BYTES", "1048576"))
    evidence_dir: str = os.environ.get("PILOT_EVIDENCE_DIR", "/var/pilot/evidence")
    evidence_retention_days: int = int(os.environ.get("PILOT_EVIDENCE_RETENTION_DAYS", "30"))
    screenshots_enabled: bool = os.environ.get("PILOT_SCREENSHOTS", "0") == "1"   # disabled by default (no redaction yet)
    enable_fuzzy: bool = os.environ.get("PILOT_ENABLE_FUZZY", "0") == "1"

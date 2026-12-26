"""Pure trigger timing and webhook signature functions."""
from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime, timedelta
from typing import Literal, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

GRACE_S = 120                  # a run this late is still "on time"; later than that it is a missed schedule
SIGNATURE_TOLERANCE_S = 300


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    interval_s: Optional[int] = Field(default=None, ge=5, le=30 * 86400)
    daily_at: Optional[str] = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    timezone: str = "UTC"

    @model_validator(mode="after")
    def _one_kind(self) -> Schedule:
        if (self.interval_s is None) == (self.daily_at is None): raise ValueError("exactly one of interval_s or daily_at")
        try: self.zone()
        except (ZoneInfoNotFoundError, ValueError) as e: raise ValueError(f"unknown timezone {self.timezone!r}") from e
        return self

    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def next_run(s: Schedule, *, after: datetime, anchor: datetime | None = None) -> datetime:
    """First occurrence strictly after `after`. Always one future instant: a stopped scheduler never accumulates a backlog."""
    if s.interval_s is not None:
        base = anchor or after
        step = timedelta(seconds=s.interval_s)
        return base + (int((after - base) / step) + 1) * step
    assert s.daily_at is not None
    hh, mm = map(int, s.daily_at.split(":"))
    local = after.astimezone(s.zone()).date()
    for d in range(4):
        day = local + timedelta(days=d)
        # fold=0: a repeated local time fires at its first occurrence; a skipped one is shifted forward by the zone offset
        at = datetime(day.year, day.month, day.day, hh, mm, tzinfo=s.zone()).astimezone(UTC)
        if at > after: return at
    raise ValueError("no next run")                                          # unreachable for a valid schedule


def due_action(next_at: datetime, now: datetime, missed: Literal["skip", "run_once"]) -> Literal["wait", "fire", "skip_missed"]:
    if next_at > now: return "wait"
    if now - next_at <= timedelta(seconds=GRACE_S) or missed == "run_once": return "fire"
    return "skip_missed"


def sign(secret: str, timestamp: str, event_id: str, body: bytes) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.{event_id}.".encode() + body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, timestamp: str, event_id: str, body: bytes, signature: str, *, now: float) -> bool:
    if not timestamp.isdigit() or abs(now - int(timestamp)) > SIGNATURE_TOLERANCE_S: return False
    return hmac.compare_digest(sign(secret, timestamp, event_id, body), signature)

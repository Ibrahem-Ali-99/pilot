"""Phase 3 trigger timing and webhook signatures (pure functions)."""
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from pilot.triggers.schedule import Schedule, due_action, next_run, sign, verify_signature


def utc(*a): return datetime(*a, tzinfo=UTC)


def test_interval_advances_without_drift_and_never_backlogs():
    s = Schedule(interval_s=60)
    assert next_run(s, after=utc(2026, 1, 1, 0, 0, 30), anchor=utc(2026, 1, 1)) == utc(2026, 1, 1, 0, 1)
    assert next_run(s, after=utc(2026, 1, 1, 10, 0, 1), anchor=utc(2026, 1, 1)) == utc(2026, 1, 1, 10, 1)


def test_daily_time_is_local_and_follows_dst():
    s = Schedule(daily_at="09:00", timezone="Europe/Berlin")
    assert next_run(s, after=utc(2026, 3, 27, 12)) == utc(2026, 3, 28, 8)        # CET
    assert next_run(s, after=utc(2026, 3, 29, 12)) == utc(2026, 3, 30, 7)        # CEST


def test_nonexistent_and_repeated_local_times_fire_once():
    spring = Schedule(daily_at="02:30", timezone="Europe/Berlin")
    a = next_run(spring, after=utc(2026, 3, 28, 12))
    assert a.astimezone(spring.zone()).day == 29 and next_run(spring, after=a).astimezone(spring.zone()).day == 30
    b = next_run(spring, after=utc(2026, 10, 24, 12))                            # 02:30 happens twice on the 25th
    assert next_run(spring, after=b).astimezone(spring.zone()).day == 26


@pytest.mark.parametrize("bad", [{}, {"interval_s": 1}, {"interval_s": 60, "daily_at": "09:00"}, {"daily_at": "25:00"}, {"daily_at": "09:00", "timezone": "Mars/Olympus"}])
def test_invalid_schedules(bad):
    with pytest.raises(ValidationError):
        Schedule(**bad)


def test_missed_policy_is_explicit():
    now = utc(2026, 1, 1, 12)
    assert due_action(now - timedelta(seconds=5), now, "skip") == "fire"
    assert due_action(now - timedelta(hours=3), now, "skip") == "skip_missed"
    assert due_action(now - timedelta(hours=3), now, "run_once") == "fire"
    assert due_action(now + timedelta(seconds=1), now, "skip") == "wait"


def test_webhook_signature_binds_body_event_and_time():
    now = 1_800_000_000
    sig = sign("s3cret", str(now), "evt-1", b'{"a":1}')
    assert verify_signature("s3cret", str(now), "evt-1", b'{"a":1}', sig, now=now)
    for args in ((str(now), "evt-1", b'{"a":2}'), (str(now), "evt-2", b'{"a":1}'), (str(now + 1), "evt-1", b'{"a":1}')):
        assert not verify_signature("s3cret", *args, sig, now=now)
    assert not verify_signature("other", str(now), "evt-1", b'{"a":1}', sig, now=now)
    assert not verify_signature("s3cret", str(now), "evt-1", b'{"a":1}', sig, now=now + 301)
    assert not verify_signature("s3cret", "nan", "evt-1", b'{"a":1}', sig, now=now)

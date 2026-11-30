from datetime import UTC, datetime, timedelta

import pytest

from app.auth import ApiError
from app.routes.admin import can_manage, can_set_role, health_status, liveness_health, parse_range


def test_dashboard_range():
    span, bucket, hist = parse_range("6h")
    assert (span, bucket, hist) == (timedelta(hours=6), timedelta(minutes=5), timedelta(days=7))
    assert parse_range("30d")[2] == timedelta(days=30)
    assert parse_range("1h")[:2] == (timedelta(hours=1), timedelta(seconds=30))
    for r in ("1h", "24h", "7d", "30d"):
        assert parse_range(r)[0] / parse_range(r)[1] <= 200   # never thousands of points
    with pytest.raises(ApiError) as e:
        parse_range("1y")
    assert e.value.code == "bad_range"


def test_who_can_manage_whom():
    assert can_manage("admin", "recipient")
    assert not can_manage("admin", "admin")
    assert can_manage("superadmin", "admin")
    assert not can_manage("superadmin", "superadmin")


def test_role_changes():
    assert can_set_role("admin", "recipient", "admin")            # promote
    assert not can_set_role("admin", "admin", "recipient")        # demote is superadmin-only
    assert can_set_role("superadmin", "admin", "recipient")
    assert not can_set_role("superadmin", "superadmin", "admin")  # never moves
    assert not can_set_role("superadmin", "recipient", "superadmin")


def test_health_status():
    now = datetime.now(UTC)
    assert health_status(True, now - timedelta(seconds=5), now) == "ok"
    assert health_status(True, now - timedelta(seconds=31), now) == "down"   # stale heartbeat
    assert health_status(True, now - timedelta(hours=1), now, None) == "ok"  # retained status, no heartbeat
    assert health_status(False, now, now) == "down"
    assert health_status(True, None, now) == "down"


def test_liveness_health_reads_the_services_ok_flag():
    body = {"ok": True, "models": ["wide_2.7x", "tight_98"], "ollama": None, "providers": ["CPUExecutionProvider"]}
    assert liveness_health(body) == ("ok", {"models": "wide_2.7x, tight_98", "providers": "CPUExecutionProvider"})
    assert liveness_health({"ok": False, "models": []})[0] == "down"   # no model loaded
    assert liveness_health({"models": ["x"]})[0] == "down"              # missing ok = not ok
    assert liveness_health(["ok"]) == ("down", {"error": "bad_response"})

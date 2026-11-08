from datetime import UTC, datetime, timedelta

from app.routes.admin import can_manage, can_set_role, health_status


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

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.scheduling import resolve_local_bound, rule_interval_utc
from app.models.appointment import Appointment
from app.models.availability_rule import AvailabilityRule
from app.models.user import User, UserRole

IST = ZoneInfo("Asia/Kolkata")


def _next_wednesday_date() -> date:
    today = datetime.now(IST).date()
    days_ahead = (2 - today.weekday()) % 7 or 7
    return today + timedelta(days=days_ahead)


def _wed_iso(hour: int, minute: int = 0, day_offset: int = 0) -> str:
    d = _next_wednesday_date() + timedelta(days=day_offset)
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=IST).isoformat()


def _register(client: TestClient, email: str, name: str = "User") -> dict:
    resp = client.post(
        "/auth/register",
        json={"email": email, "full_name": name, "password": "password123"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _auth_header(client: TestClient, email: str) -> dict[str, str]:
    resp = client.post(
        "/auth/login",
        data={"username": email, "password": "password123"},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _seed_setup(
    client: TestClient,
    db_session: Session,
    *,
    prefix: str,
    currency: str = "INR",
    duration_minutes: int = 30,
    price_cents: int = 50000,
    start_time: str = "09:00:00",
    end_time: str = "17:00:00",
) -> dict:
    _register(client, f"{prefix}_admin@example.com", "Admin")
    client_user = _register(client, f"{prefix}_client@example.com", "Client")
    provider_user = _register(client, f"{prefix}_prov@example.com", "Provider")

    admin_row = db_session.scalar(
        select(User).where(User.email == f"{prefix}_admin@example.com")
    )
    assert admin_row is not None
    admin_row.role = UserRole.ADMIN
    db_session.commit()

    admin_h = _auth_header(client, f"{prefix}_admin@example.com")
    client_h = _auth_header(client, f"{prefix}_client@example.com")
    provider_h = _auth_header(client, f"{prefix}_prov@example.com")

    svc = client.post(
        "/services",
        json={
            "name": f"{prefix} Service",
            "duration_minutes": duration_minutes,
            "price_cents": price_cents,
            "currency": currency,
        },
        headers=admin_h,
    )
    assert svc.status_code == 201, svc.text

    prov = client.post(
        "/providers",
        json={"user_id": provider_user["id"], "bio": "Bio", "timezone": "Asia/Kolkata"},
        headers=admin_h,
    )
    assert prov.status_code == 201, prov.text

    service_id = svc.json()["id"]
    provider_id = prov.json()["id"]
    assert (
        client.post(
            f"/providers/{provider_id}/services/{service_id}", headers=admin_h
        ).status_code
        == 201
    )
    rule = client.post(
        f"/providers/{provider_id}/availability",
        json={"day_of_week": 2, "start_time": start_time, "end_time": end_time},
        headers=admin_h,
    )
    assert rule.status_code == 201, rule.text

    return {
        "admin_h": admin_h,
        "client_h": client_h,
        "provider_h": provider_h,
        "client_id": client_user["id"],
        "provider_id": provider_id,
        "service_id": service_id,
        "rule_id": rule.json()["id"],
    }


def test_provider_role_promotion_and_currency_snapshot(
    client: TestClient,
    db_session: Session,
) -> None:
    ctx = _seed_setup(client, db_session, prefix="cur", currency="inr", price_cents=75000)

    # User promoted from client -> provider automatically
    me = client.get("/auth/me", headers=ctx["provider_h"])
    assert me.status_code == 200
    assert me.json()["role"] == "provider"

    # Invalid currency rejected
    bad_cur = client.post(
        "/services",
        json={
            "name": "Bad Currency",
            "duration_minutes": 30,
            "price_cents": 100,
            "currency": "12$",
        },
        headers=ctx["admin_h"],
    )
    assert bad_cur.status_code == 422

    # Appointment snapshots price and uppercased currency
    booked = client.post(
        "/appointments",
        json={
            "provider_id": ctx["provider_id"],
            "service_id": ctx["service_id"],
            "start_at": _wed_iso(10, 0),
        },
        headers=ctx["client_h"],
    )
    assert booked.status_code == 201, booked.text
    appt = booked.json()
    assert appt["price_cents"] == 75000
    assert appt["currency"] == "INR"
    assert appt["expires_at"] is not None

    # Updating the service later does not mutate existing appointment snapshot
    patch = client.patch(
        f"/services/{ctx['service_id']}",
        json={"price_cents": 99000, "currency": "USD"},
        headers=ctx["admin_h"],
    )
    assert patch.status_code == 200
    fetched = client.get(f"/appointments/{appt['id']}", headers=ctx["client_h"])
    assert fetched.json()["price_cents"] == 75000
    assert fetched.json()["currency"] == "INR"


def test_slots_and_overrides_precedence(
    client: TestClient,
    db_session: Session,
) -> None:
    ctx = _seed_setup(
        client,
        db_session,
        prefix="slot",
        start_time="09:00:00",
        end_time="12:00:00",
    )
    wed = _next_wednesday_date()

    base_slots = client.get(
        f"/providers/{ctx['provider_id']}/slots",
        params={"service_id": ctx["service_id"], "date": wed.isoformat()},
    )
    assert base_slots.status_code == 200, base_slots.text
    starts = [s["local_start"][11:16] for s in base_slots.json()]
    assert starts == ["09:00", "09:30", "10:00", "10:30", "11:00", "11:30"]

    # Blocked override removes 10:00 and 10:30 and rejects booking
    blk = client.post(
        f"/providers/{ctx['provider_id']}/overrides",
        json={
            "start_at": _wed_iso(10, 0),
            "end_at": _wed_iso(11, 0),
            "is_available": False,
            "reason": "Lunch",
        },
        headers=ctx["provider_h"],
    )
    assert blk.status_code == 201, blk.text
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(10, 0),
            },
            headers=ctx["client_h"],
        ).status_code
        == 409
    )

    # Extra-hours override opens 12:00-13:00; blocked override inside it takes precedence
    assert (
        client.post(
            f"/providers/{ctx['provider_id']}/overrides",
            json={
                "start_at": _wed_iso(12, 0),
                "end_at": _wed_iso(13, 0),
                "is_available": True,
                "reason": "Extended shift",
            },
            headers=ctx["provider_h"],
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/providers/{ctx['provider_id']}/overrides",
            json={
                "start_at": _wed_iso(12, 0),
                "end_at": _wed_iso(12, 30),
                "is_available": False,
                "reason": "Quick break",
            },
            headers=ctx["provider_h"],
        ).status_code
        == 201
    )
    updated_slots = client.get(
        f"/providers/{ctx['provider_id']}/slots",
        params={"service_id": ctx["service_id"], "date": wed.isoformat()},
    )
    updated_starts = [s["local_start"][11:16] for s in updated_slots.json()]
    assert updated_starts == ["09:00", "09:30", "11:00", "11:30", "12:30"]


def test_lead_time_horizon_and_buffer_policy(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _seed_setup(client, db_session, prefix="pol")

    too_soon = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": too_soon,
            },
            headers=ctx["client_h"],
        ).status_code
        == 422
    )

    too_far = (datetime.now(UTC) + timedelta(days=120)).isoformat()
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": too_far,
            },
            headers=ctx["client_h"],
        ).status_code
        == 422
    )

    monkeypatch.setattr(settings, "buffer_minutes", 15)
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(10, 0),
            },
            headers=ctx["client_h"],
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(10, 30),
            },
            headers=ctx["client_h"],
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(10, 45),
            },
            headers=ctx["client_h"],
        ).status_code
        == 201
    )


def test_pending_expiry_and_cap(
    client: TestClient,
    db_session: Session,
) -> None:
    ctx = _seed_setup(client, db_session, prefix="exp")

    ids = []
    for hour in (10, 11, 12):
        r = client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(hour, 0),
            },
            headers=ctx["client_h"],
        )
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])

    # 4th active pending hold exceeds max_pending_per_client (3)
    overflow = client.post(
        "/appointments",
        json={
            "provider_id": ctx["provider_id"],
            "service_id": ctx["service_id"],
            "start_at": _wed_iso(13, 0),
        },
        headers=ctx["client_h"],
    )
    assert overflow.status_code == 429

    # Mark first pending booking expired; next POST sweeps it lazily
    first_appt = db_session.get(Appointment, ids[0])
    assert first_appt is not None
    first_appt.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()

    fourth = client.post(
        "/appointments",
        json={
            "provider_id": ctx["provider_id"],
            "service_id": ctx["service_id"],
            "start_at": _wed_iso(13, 0),
        },
        headers=ctx["client_h"],
    )
    assert fourth.status_code == 201, fourth.text

    expired_row = client.get(f"/appointments/{ids[0]}", headers=ctx["client_h"])
    assert expired_row.json()["status"] == "cancelled"

    events = client.get(f"/appointments/{ids[0]}/events", headers=ctx["client_h"]).json()
    assert events[-1]["to_status"] == "cancelled"
    assert events[-1]["reason"] == "expired"
    assert events[-1]["actor_user_id"] is None


def test_idempotency_key_replay_and_mismatch(
    client: TestClient,
    db_session: Session,
) -> None:
    ctx = _seed_setup(client, db_session, prefix="idem")
    payload = {
        "provider_id": ctx["provider_id"],
        "service_id": ctx["service_id"],
        "start_at": _wed_iso(10, 0),
    }

    assert (
        client.post(
            "/appointments",
            json=payload,
            headers={**ctx["client_h"], "Idempotency-Key": "   "},
        ).status_code
        == 422
    )

    first = client.post(
        "/appointments",
        json=payload,
        headers={**ctx["client_h"], "Idempotency-Key": "booking-key-1"},
    )
    assert first.status_code == 201, first.text

    replay = client.post(
        "/appointments",
        json=payload,
        headers={**ctx["client_h"], "Idempotency-Key": "booking-key-1"},
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == first.json()["id"]

    mismatch = client.post(
        "/appointments",
        json={**payload, "start_at": _wed_iso(11, 0)},
        headers={**ctx["client_h"], "Idempotency-Key": "booking-key-1"},
    )
    assert mismatch.status_code == 409


def test_reschedule_and_audit_events(
    client: TestClient,
    db_session: Session,
) -> None:
    ctx = _seed_setup(client, db_session, prefix="resch")

    a1 = client.post(
        "/appointments",
        json={
            "provider_id": ctx["provider_id"],
            "service_id": ctx["service_id"],
            "start_at": _wed_iso(10, 0),
        },
        headers=ctx["client_h"],
    ).json()
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(11, 0),
            },
            headers=ctx["client_h"],
        ).status_code
        == 201
    )

    # Cannot reschedule into occupied slot
    assert (
        client.patch(
            f"/appointments/{a1['id']}/reschedule",
            json={"start_at": _wed_iso(11, 0)},
            headers=ctx["client_h"],
        ).status_code
        == 409
    )

    # Move cleanly to 12:00
    moved = client.patch(
        f"/appointments/{a1['id']}/reschedule",
        json={"start_at": _wed_iso(12, 0), "reason": "flight delayed"},
        headers=ctx["client_h"],
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["start_at"] != a1["start_at"]

    assert (
        client.patch(
            f"/appointments/{a1['id']}/status",
            json={"status": "confirmed"},
            headers=ctx["provider_h"],
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/appointments/{a1['id']}/status",
            json={"status": "completed"},
            headers=ctx["provider_h"],
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/appointments/{a1['id']}/reschedule",
            json={"start_at": _wed_iso(13, 0)},
            headers=ctx["client_h"],
        ).status_code
        == 409
    )

    events = client.get(f"/appointments/{a1['id']}/events", headers=ctx["client_h"]).json()
    assert [e["to_status"] for e in events] == [
        "pending",
        "pending",
        "confirmed",
        "completed",
    ]
    assert "flight delayed" in (events[1]["reason"] or "")


def test_cursor_pagination_and_date_filter(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "max_pending_per_client", 10)
    ctx = _seed_setup(client, db_session, prefix="page")

    created_ids = []
    for hour in (10, 11, 12, 13):
        r = client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(hour, 0),
            },
            headers=ctx["client_h"],
        )
        assert r.status_code == 201
        created_ids.append(r.json()["id"])

    p1 = client.get(
        "/appointments",
        params={"limit": 2, "order": "asc"},
        headers=ctx["client_h"],
    ).json()
    assert [item["id"] for item in p1["items"]] == created_ids[:2]
    assert p1["next_cursor"] is not None

    p2 = client.get(
        "/appointments",
        params={"limit": 2, "order": "asc", "cursor": p1["next_cursor"]},
        headers=ctx["client_h"],
    ).json()
    assert [item["id"] for item in p2["items"]] == created_ids[2:]
    assert p2["next_cursor"] is None

    filtered = client.get(
        "/appointments",
        params={"from_at": _wed_iso(11, 0), "to_at": _wed_iso(12, 0)},
        headers=ctx["client_h"],
    ).json()
    assert sorted(item["id"] for item in filtered["items"]) == sorted(created_ids[1:3])

    assert (
        client.get(
            "/appointments",
            params={"cursor": "not-a-valid-cursor"},
            headers=ctx["client_h"],
        ).status_code
        == 422
    )


def test_deactivation_guards_and_force(
    client: TestClient,
    db_session: Session,
) -> None:
    ctx = _seed_setup(client, db_session, prefix="guard")
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(10, 0),
            },
            headers=ctx["client_h"],
        ).status_code
        == 201
    )

    assert client.delete(f"/services/{ctx['service_id']}", headers=ctx["admin_h"]).status_code == 409
    assert (
        client.patch(
            f"/services/{ctx['service_id']}",
            json={"is_active": False},
            headers=ctx["admin_h"],
        ).status_code
        == 409
    )
    assert client.delete(f"/providers/{ctx['provider_id']}", headers=ctx["admin_h"]).status_code == 409
    assert (
        client.patch(
            f"/providers/{ctx['provider_id']}",
            json={"is_active": False},
            headers=ctx["admin_h"],
        ).status_code
        == 409
    )
    assert (
        client.delete(
            f"/providers/{ctx['provider_id']}/services/{ctx['service_id']}",
            headers=ctx["admin_h"],
        ).status_code
        == 409
    )
    assert (
        client.delete(
            f"/providers/{ctx['provider_id']}/availability/{ctx['rule_id']}",
            headers=ctx["admin_h"],
        ).status_code
        == 409
    )

    assert (
        client.delete(
            f"/providers/{ctx['provider_id']}/availability/{ctx['rule_id']}",
            params={"force": "true"},
            headers=ctx["admin_h"],
        ).status_code
        == 204
    )
    assert (
        client.delete(
            f"/providers/{ctx['provider_id']}/services/{ctx['service_id']}",
            params={"force": "true"},
            headers=ctx["admin_h"],
        ).status_code
        == 204
    )
    assert (
        client.delete(
            f"/providers/{ctx['provider_id']}",
            params={"force": "true"},
            headers=ctx["admin_h"],
        ).status_code
        == 204
    )
    assert (
        client.delete(
            f"/services/{ctx['service_id']}",
            params={"force": "true"},
            headers=ctx["admin_h"],
        ).status_code
        == 204
    )


def test_overnight_shift_api(
    client: TestClient,
    db_session: Session,
) -> None:
    ctx = _seed_setup(
        client,
        db_session,
        prefix="night",
        start_time="22:00:00",
        end_time="02:00:00",
    )

    # Wed 23:30 -> Thu 00:00 IST
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(23, 30),
            },
            headers=ctx["client_h"],
        ).status_code
        == 201
    )
    # Thu 01:00 -> 01:30 IST (belongs to Wednesday overnight shift)
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(1, 0, day_offset=1),
            },
            headers=ctx["client_h"],
        ).status_code
        == 201
    )
    # Thu 02:00 is outside
    assert (
        client.post(
            "/appointments",
            json={
                "provider_id": ctx["provider_id"],
                "service_id": ctx["service_id"],
                "start_at": _wed_iso(2, 0, day_offset=1),
            },
            headers=ctx["client_h"],
        ).status_code
        == 409
    )

    thursday = _next_wednesday_date() + timedelta(days=1)
    thu_slots = client.get(
        f"/providers/{ctx['provider_id']}/slots",
        params={"service_id": ctx["service_id"], "date": thursday.isoformat()},
    )
    assert thu_slots.status_code == 200
    assert [s["local_start"][11:16] for s in thu_slots.json()] == [
        "00:00",
        "00:30",
        "01:30",
    ]


def test_dst_transitions_unit() -> None:
    ny = ZoneInfo("America/New_York")

    # US spring forward: 2027-03-14 skips 02:00-02:59
    assert resolve_local_bound(date(2027, 3, 14), time(2, 30), ny) is None
    spring_rule = AvailabilityRule(
        provider_id=1,
        day_of_week=6,
        start_time=time(1, 0),
        end_time=time(4, 0),
        is_active=True,
    )
    spring_win = rule_interval_utc(date(2027, 3, 14), spring_rule, ny)
    assert spring_win is not None
    assert spring_win[1] - spring_win[0] == timedelta(hours=2)

    # US fall back: 2027-11-07 repeats 01:00-01:59
    fall_rule = AvailabilityRule(
        provider_id=1,
        day_of_week=6,
        start_time=time(1, 0),
        end_time=time(3, 0),
        is_active=True,
    )
    fall_win = rule_interval_utc(date(2027, 11, 7), fall_rule, ny)
    assert fall_win is not None
    assert fall_win[1] - fall_win[0] == timedelta(hours=3)
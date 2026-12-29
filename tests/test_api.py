from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User, UserRole


def _register_user(
    client: TestClient,
    email: str,
    full_name: str,
    password: str = "password123",
    extra: dict | None = None,
) -> dict:
    payload = {"email": email, "full_name": full_name, "password": password}
    if extra:
        payload.update(extra)
    resp = client.post("/auth/register", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _auth_header(client: TestClient, email: str, password: str = "password123") -> dict:
    resp = client.post(
        "/auth/login",
        data={"username": email, "password": password},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _next_wednesday_iso(hour: int, minute: int = 0) -> str:
    tz = ZoneInfo("Asia/Kolkata")
    today = datetime.now(tz).date()
    days_ahead = (2 - today.weekday()) % 7 or 7
    target_date = today + timedelta(days=days_ahead)
    return datetime(target_date.year, target_date.month, target_date.day, hour, minute, tzinfo=tz).isoformat()


def test_health(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200


def test_auth_flow(client: TestClient) -> None:
    created = _register_user(
        client,
        "pytest_alice@example.com",
        "Pytest Alice",
        extra={"role": "admin"},
    )
    assert created["role"] == "client"
    assert "hashed_password" not in created
    assert "password" not in created

    dup = client.post(
        "/auth/register",
        json={
            "email": "PYTEST_ALICE@example.com",
            "full_name": "Pytest Alice",
            "password": "password123",
        },
    )
    assert dup.status_code == 409

    bad_pw = client.post(
        "/auth/login",
        data={"username": "pytest_alice@example.com", "password": "wrongpassword"},
    )
    missing_user = client.post(
        "/auth/login",
        data={"username": "pytest_nobody@example.com", "password": "password123"},
    )
    assert bad_pw.status_code == 401
    assert missing_user.status_code == 401
    assert bad_pw.json()["detail"] == missing_user.json()["detail"]

    unauth = client.get("/auth/me")
    assert unauth.status_code == 401

    headers = _auth_header(client, "PYTEST_ALICE@example.com")
    me = client.get("/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "pytest_alice@example.com"


def test_full_booking_and_permissions_flow(
    client: TestClient,
    db_session: Session,
) -> None:
    _register_user(client, "pytest_admin@example.com", "Admin")
    client_user = _register_user(client, "pytest_client@example.com", "Client")
    stranger = _register_user(client, "pytest_stranger@example.com", "Stranger")
    provider_user = _register_user(client, "pytest_provider@example.com", "Provider")

    admin_row = db_session.scalar(
        select(User).where(User.email == "pytest_admin@example.com")
    )
    assert admin_row is not None
    admin_row.role = UserRole.ADMIN
    db_session.commit()

    admin_h = _auth_header(client, "pytest_admin@example.com")
    client_h = _auth_header(client, "pytest_client@example.com")
    stranger_h = _auth_header(client, "pytest_stranger@example.com")
    provider_h = _auth_header(client, "pytest_provider@example.com")

    # RBAC: client cannot create a service
    forbidden_svc = client.post(
        "/services",
        json={"name": "Blocked Cut", "duration_minutes": 30, "price_cents": 2000},
        headers=client_h,
    )
    assert forbidden_svc.status_code == 403

    # Admin creates service, provider, link, and Wednesday availability
    svc_resp = client.post(
        "/services",
        json={
            "name": "Pytest Haircut",
            "description": "Test service",
            "duration_minutes": 30,
            "price_cents": 2500,
        },
        headers=admin_h,
    )
    assert svc_resp.status_code == 201
    service_id = svc_resp.json()["id"]

    prov_resp = client.post(
        "/providers",
        json={"user_id": provider_user["id"], "bio": "Stylist", "timezone": "Asia/Kolkata"},
        headers=admin_h,
    )
    assert prov_resp.status_code == 201
    provider_id = prov_resp.json()["id"]

    link_resp = client.post(
        f"/providers/{provider_id}/services/{service_id}",
        headers=admin_h,
    )
    assert link_resp.status_code == 201

    avail_resp = client.post(
        f"/providers/{provider_id}/availability",
        json={"day_of_week": 2, "start_time": "09:00:00", "end_time": "17:00:00"},
        headers=admin_h,
    )
    assert avail_resp.status_code == 201

    # Valid booking at 10:00 IST -> 04:30 UTC
    slot_1000 = _next_wednesday_iso(10, 0)
    appt_resp = client.post(
        "/appointments",
        json={"provider_id": provider_id, "service_id": service_id, "start_at": slot_1000},
        headers=client_h,
    )
    assert appt_resp.status_code == 201
    appt = appt_resp.json()
    appt_id = appt["id"]
    assert appt["client_id"] == client_user["id"]
    assert appt["price_cents"] == 2500
    assert appt["status"] == "pending"
    assert appt["start_at"].endswith("T04:30:00Z")
    assert appt["end_at"].endswith("T05:00:00Z")

    # Overlapping slot -> 409 from PostgreSQL exclusion constraint
    overlap_resp = client.post(
        "/appointments",
        json={
            "provider_id": provider_id,
            "service_id": service_id,
            "start_at": _next_wednesday_iso(10, 15),
        },
        headers=client_h,
    )
    assert overlap_resp.status_code == 409
    assert "overlaps" in overlap_resp.json()["detail"].lower()

    # Back-to-back slot -> 201
    b2b_resp = client.post(
        "/appointments",
        json={
            "provider_id": provider_id,
            "service_id": service_id,
            "start_at": _next_wednesday_iso(10, 30),
        },
        headers=client_h,
    )
    assert b2b_resp.status_code == 201

    # Outside working hours -> 409
    after_hours = client.post(
        "/appointments",
        json={
            "provider_id": provider_id,
            "service_id": service_id,
            "start_at": _next_wednesday_iso(18, 0),
        },
        headers=client_h,
    )
    assert after_hours.status_code == 409

    # Unrelated user cannot view or cancel someone else's appointment
    assert stranger["id"] != client_user["id"]
    assert client.get(f"/appointments/{appt_id}", headers=stranger_h).status_code == 403
    assert (
        client.patch(
            f"/appointments/{appt_id}/status",
            json={"status": "cancelled"},
            headers=stranger_h,
        ).status_code
        == 403
    )

    # Client cannot confirm, provider can confirm, client can cancel
    assert (
        client.patch(
            f"/appointments/{appt_id}/status",
            json={"status": "confirmed"},
            headers=client_h,
        ).status_code
        == 403
    )
    confirm_resp = client.patch(
        f"/appointments/{appt_id}/status",
        json={"status": "confirmed"},
        headers=provider_h,
    )
    assert confirm_resp.status_code == 200
    assert confirm_resp.json()["status"] == "confirmed"

    cancel_resp = client.patch(
        f"/appointments/{appt_id}/status",
        json={"status": "cancelled"},
        headers=client_h,
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == "cancelled"

    # Re-booking the cancelled slot succeeds
    rebook_resp = client.post(
        "/appointments",
        json={"provider_id": provider_id, "service_id": service_id, "start_at": slot_1000},
        headers=client_h,
    )
    assert rebook_resp.status_code == 201
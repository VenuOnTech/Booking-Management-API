import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from threading import Barrier
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.security import create_access_token, hash_password
from app.main import app
from app.models.appointment import Appointment
from app.models.availability_rule import AvailabilityRule
from app.models.idempotency_key import IdempotencyKey
from app.models.provider import Provider
from app.models.provider_service import ProviderService
from app.models.service import Service
from app.models.user import User, UserRole

IST = ZoneInfo("Asia/Kolkata")


def _next_wednesday_iso(hour: int = 10) -> str:
    today = datetime.now(IST).date()
    days_ahead = (2 - today.weekday()) % 7 or 7
    d = today + timedelta(days=days_ahead)
    return datetime(d.year, d.month, d.day, hour, 0, tzinfo=IST).isoformat()


def _create_committed_scenario(num_clients: int) -> dict:
    tag = uuid.uuid4().hex[:10]
    pw_hash = hash_password("password123")
    with SessionLocal() as db:
        provider_user = User(
            email=f"conc_prov_{tag}@example.com",
            full_name="Conc Provider",
            hashed_password=pw_hash,
            role=UserRole.PROVIDER,
        )
        clients = [
            User(
                email=f"conc_client_{i}_{tag}@example.com",
                full_name=f"Conc Client {i}",
                hashed_password=pw_hash,
                role=UserRole.CLIENT,
            )
            for i in range(num_clients)
        ]
        service = Service(
            name=f"Conc Service {tag}",
            duration_minutes=30,
            price_cents=1000,
            currency="USD",
        )
        db.add_all([provider_user, *clients, service])
        db.flush()

        provider = Provider(
            user_id=provider_user.id,
            bio="Concurrency Provider",
            timezone="Asia/Kolkata",
        )
        db.add(provider)
        db.flush()

        db.add(ProviderService(provider_id=provider.id, service_id=service.id))
        db.add(
            AvailabilityRule(
                provider_id=provider.id,
                day_of_week=2,
                start_time=time(9, 0),
                end_time=time(17, 0),
            )
        )
        db.commit()

        return {
            "user_ids": [provider_user.id, *[c.id for c in clients]],
            "client_tokens": [
                create_access_token(subject=str(c.id), token_version=0) for c in clients
            ],
            "provider_id": provider.id,
            "service_id": service.id,
        }


def _cleanup_scenario(data: dict) -> None:
    with SessionLocal() as db:
        db.execute(
            delete(Appointment).where(Appointment.provider_id == data["provider_id"])
        )
        db.execute(
            delete(IdempotencyKey).where(IdempotencyKey.user_id.in_(data["user_ids"]))
        )
        db.execute(delete(Provider).where(Provider.id == data["provider_id"]))
        db.execute(delete(Service).where(Service.id == data["service_id"]))
        db.execute(delete(User).where(User.id.in_(data["user_ids"])))
        db.commit()


def test_concurrent_double_booking_allows_exactly_one() -> None:
    workers = 8
    data = _create_committed_scenario(workers)
    slot = _next_wednesday_iso(10)
    barrier = Barrier(workers)

    def book(token: str) -> int:
        with TestClient(app) as c:
            barrier.wait()
            resp = c.post(
                "/appointments",
                json={
                    "provider_id": data["provider_id"],
                    "service_id": data["service_id"],
                    "start_at": slot,
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            return resp.status_code

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            statuses = list(pool.map(book, data["client_tokens"]))

        assert statuses.count(201) == 1, statuses
        assert statuses.count(409) == workers - 1, statuses

        with SessionLocal() as db:
            total = db.scalar(
                select(func.count(Appointment.id)).where(
                    Appointment.provider_id == data["provider_id"]
                )
            )
            assert total == 1
    finally:
        _cleanup_scenario(data)


def test_concurrent_idempotency_key_creates_single_booking() -> None:
    workers = 5
    data = _create_committed_scenario(1)
    token = data["client_tokens"][0]
    slot = _next_wednesday_iso(11)
    idem_key = f"conc-idem-{uuid.uuid4().hex}"
    barrier = Barrier(workers)

    def book(_: int) -> tuple[int, int | None]:
        with TestClient(app) as c:
            barrier.wait()
            resp = c.post(
                "/appointments",
                json={
                    "provider_id": data["provider_id"],
                    "service_id": data["service_id"],
                    "start_at": slot,
                },
                headers={
                    "Authorization": f"Bearer {token}",
                    "Idempotency-Key": idem_key,
                },
            )
            return resp.status_code, resp.json().get("id")

    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(book, range(workers)))

        assert all(code == 201 for code, _ in results), results
        returned_ids = {appt_id for _, appt_id in results}
        assert len(returned_ids) == 1, results

        with SessionLocal() as db:
            appt_count = db.scalar(
                select(func.count(Appointment.id)).where(
                    Appointment.provider_id == data["provider_id"]
                )
            )
            idem_count = db.scalar(
                select(func.count(IdempotencyKey.id)).where(
                    IdempotencyKey.key == idem_key
                )
            )
            assert appt_count == 1
            assert idem_count == 1
    finally:
        _cleanup_scenario(data)

def test_concurrent_buffer_allows_only_one_adjacent_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "buffer_minutes", 15)
    data = _create_committed_scenario(2)
    t0 = datetime.fromisoformat(_next_wednesday_iso(10))
    slots = [t0.isoformat(), (t0 + timedelta(minutes=30)).isoformat()]
    barrier = Barrier(2)

    def book(args: tuple[str, str]) -> int:
        token, slot = args
        with TestClient(app) as c:
            barrier.wait()
            resp = c.post(
                "/appointments",
                json={
                    "provider_id": data["provider_id"],
                    "service_id": data["service_id"],
                    "start_at": slot,
                },
                headers={"Authorization": f"Bearer {token}"},
            )
            return resp.status_code

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(
                pool.map(book, zip(data["client_tokens"], slots, strict=True))
            )

        assert statuses.count(201) == 1, statuses
        assert statuses.count(409) == 1, statuses
    finally:
        _cleanup_scenario(data)
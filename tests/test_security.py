from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.limiter import limiter
from app.models.user import User


def _register(
    client: TestClient,
    email: str,
    full_name: str = "Sec User",
    password: str = "password123",
) -> dict:
    resp = client.post(
        "/auth/register",
        json={"email": email, "full_name": full_name, "password": password},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_live_and_ready_endpoints(client: TestClient) -> None:
    live = client.get("/live")
    assert live.status_code == 200
    assert live.json() == {"status": "alive"}

    ready = client.get("/ready")
    assert ready.status_code == 200
    assert ready.json() == {"status": "ready", "database": "ok"}


def test_security_headers_and_docs_csp(client: TestClient) -> None:
    ready = client.get("/ready")
    assert ready.status_code == 200
    assert ready.headers.get("x-content-type-options") == "nosniff"
    assert ready.headers.get("x-frame-options") == "DENY"
    assert ready.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
    assert "content-security-policy" in ready.headers
    assert ready.headers.get("x-request-id")

    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "content-security-policy" not in docs.headers


def test_cookie_auth_and_logout_revokes_token(
    client: TestClient,
    db_session: Session,
) -> None:
    client.cookies.clear()
    try:
        _register(client, "sec_cookie@example.com")
        login = client.post(
            "/auth/login",
            data={"username": "sec_cookie@example.com", "password": "password123"},
        )
        assert login.status_code == 200, login.text
        token = login.json()["access_token"]
        set_cookie = login.headers.get("set-cookie", "").lower()
        assert f"{settings.auth_cookie_name}=" in set_cookie
        assert "httponly" in set_cookie

        # Cookie-only auth (no Authorization header)
        me_cookie = client.get("/auth/me")
        assert me_cookie.status_code == 200
        assert me_cookie.json()["email"] == "sec_cookie@example.com"

        # Logout increments token_version and deletes cookie
        logout = client.post("/auth/logout")
        assert logout.status_code == 200
        assert client.get("/auth/me").status_code == 401
        assert (
            client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code
            == 401
        )

        user = db_session.scalar(select(User).where(User.email == "sec_cookie@example.com"))
        assert user is not None
        assert user.token_version == 1

        # Fresh login works with the incremented token_version
        relogin = client.post(
            "/auth/login",
            data={"username": "sec_cookie@example.com", "password": "password123"},
        )
        assert relogin.status_code == 200
        assert client.get("/auth/me").status_code == 200
    finally:
        client.cookies.clear()


def test_login_lockout_and_recovery(
    client: TestClient,
    db_session: Session,
) -> None:
    client.cookies.clear()
    try:
        _register(client, "sec_lock@example.com")

        for _ in range(settings.max_failed_login_attempts):
            resp = client.post(
                "/auth/login",
                data={"username": "sec_lock@example.com", "password": "wrongpassword"},
            )
            assert resp.status_code == 401
            assert resp.json()["detail"] == "Invalid email or password."

        user = db_session.scalar(select(User).where(User.email == "sec_lock@example.com"))
        assert user is not None
        assert user.failed_login_attempts == settings.max_failed_login_attempts
        assert user.locked_until is not None

        # Reset rate limiter so we specifically assert lockout (401), not 429
        limiter.reset()
        locked_attempt = client.post(
            "/auth/login",
            data={"username": "sec_lock@example.com", "password": "password123"},
        )
        assert locked_attempt.status_code == 401
        assert locked_attempt.json()["detail"] == "Invalid email or password."

        # Fast-forward lockout expiry
        user.locked_until = datetime.now(UTC) - timedelta(seconds=1)
        db_session.commit()

        limiter.reset()
        recovered = client.post(
            "/auth/login",
            data={"username": "sec_lock@example.com", "password": "password123"},
        )
        assert recovered.status_code == 200
        db_session.refresh(user)
        assert user.failed_login_attempts == 0
        assert user.locked_until is None
    finally:
        client.cookies.clear()


def test_auth_rate_limits(client: TestClient) -> None:
    client.cookies.clear()
    try:
        for _ in range(5):
            r = client.post(
                "/auth/login",
                data={"username": "rl_missing@example.com", "password": "password123"},
            )
            assert r.status_code == 401
        assert (
            client.post(
                "/auth/login",
                data={"username": "rl_missing@example.com", "password": "password123"},
            ).status_code
            == 429
        )

        limiter.reset()
        for i in range(5):
            r = client.post(
                "/auth/register",
                json={
                    "email": f"rl_reg_{i}@example.com",
                    "full_name": f"RL {i}",
                    "password": "password123",
                },
            )
            assert r.status_code == 201
        assert (
            client.post(
                "/auth/register",
                json={
                    "email": "rl_reg_overflow@example.com",
                    "full_name": "Overflow",
                    "password": "password123",
                },
            ).status_code
            == 429
        )
    finally:
        client.cookies.clear()
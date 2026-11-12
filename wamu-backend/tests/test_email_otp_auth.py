"""Email OTP signup / login + refresh persistence."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.database import Base, get_db
from app.core.security import hash_token
from app.main import app
from app.models.user import OtpChallenge, User

TEST_DB = "sqlite+aiosqlite:///:memory:"


@pytest_asyncio.fixture
async def client_factory():
    engine = create_async_engine(TEST_DB, future=True)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async def override_get_db():
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac, session_factory

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_request_and_verify_email_otp_creates_user(client_factory):
    client, _ = client_factory
    r = await client.post(
        "/api/v1/auth/request-email-otp",
        json={"email": "Aron@Example.com"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["message"] == "OTP sent"

    r = await client.post(
        "/api/v1/auth/verify-email-otp",
        json={"email": "aron@example.com", "code": "123456"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["access_token"]
    assert body["refresh_token"]
    assert body["is_new_user"] is True
    assert body["user"]["email"] == "aron@example.com"
    assert body["user"]["email_verified"] is True
    assert body["user"]["phone"] is None


@pytest.mark.asyncio
async def test_email_otp_returning_user_not_new(client_factory):
    client, _ = client_factory
    await client.post("/api/v1/auth/request-email-otp", json={"email": "back@wamu.ug"})
    first = await client.post(
        "/api/v1/auth/verify-email-otp",
        json={"email": "back@wamu.ug", "code": "123456"},
    )
    assert first.status_code == 200
    assert first.json()["is_new_user"] is True

    await client.post("/api/v1/auth/request-email-otp", json={"email": "back@wamu.ug"})
    second = await client.post(
        "/api/v1/auth/verify-email-otp",
        json={"email": "back@wamu.ug", "code": "123456"},
    )
    assert second.status_code == 200
    assert second.json()["is_new_user"] is False
    assert second.json()["user"]["id"] == first.json()["user"]["id"]


@pytest.mark.asyncio
async def test_email_otp_wrong_code(client_factory):
    client, _ = client_factory
    await client.post("/api/v1/auth/request-email-otp", json={"email": "bad@wamu.ug"})
    r = await client.post(
        "/api/v1/auth/verify-email-otp",
        json={"email": "bad@wamu.ug", "code": "000000"},
    )
    assert r.status_code == 400
    assert "Invalid" in r.json()["detail"]


@pytest.mark.asyncio
async def test_email_otp_expired(client_factory):
    client, session_factory = client_factory
    async with session_factory() as session:
        session.add(
            OtpChallenge(
                phone=None,
                email="late@wamu.ug",
                channel="EMAIL",
                code_hash=hash_token("123456"),
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            )
        )
        await session.commit()

    r = await client.post(
        "/api/v1/auth/verify-email-otp",
        json={"email": "late@wamu.ug", "code": "123456"},
    )
    assert r.status_code == 400
    assert "expired" in r.json()["detail"].lower()


@pytest.mark.asyncio
async def test_refresh_after_email_signup_no_reotp(client_factory):
    client, _ = client_factory
    await client.post("/api/v1/auth/request-email-otp", json={"email": "stay@wamu.ug"})
    login = await client.post(
        "/api/v1/auth/verify-email-otp",
        json={"email": "stay@wamu.ug", "code": "123456"},
    )
    assert login.status_code == 200
    refresh = login.json()["refresh_token"]

    r = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh})
    assert r.status_code == 200, r.text
    assert r.json()["access_token"]
    assert r.json()["refresh_token"] != refresh
    assert r.json()["user"]["email"] == "stay@wamu.ug"


@pytest.mark.asyncio
async def test_phone_otp_still_works(client_factory):
    client, session_factory = client_factory
    async with session_factory() as session:
        session.add(
            OtpChallenge(
                phone="+256700000088",
                email=None,
                channel="PHONE",
                code_hash=hash_token("123456"),
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
        )
        await session.commit()

    r = await client.post(
        "/api/v1/auth/verify-otp",
        json={"phone": "+256700000088", "code": "123456"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["user"]["phone"] == "+256700000088"


@pytest.mark.asyncio
async def test_email_user_row_has_null_phone(client_factory):
    client, session_factory = client_factory
    await client.post("/api/v1/auth/request-email-otp", json={"email": "nullphone@wamu.ug"})
    await client.post(
        "/api/v1/auth/verify-email-otp",
        json={"email": "nullphone@wamu.ug", "code": "123456"},
    )
    async with session_factory() as session:
        from sqlalchemy import select

        user = (
            await session.execute(select(User).where(User.email == "nullphone@wamu.ug"))
        ).scalar_one()
        assert user.phone is None
        assert user.email_verified is True

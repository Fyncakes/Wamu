"""Auth service: OTP request/verify, JWT + refresh sessions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.admins import is_permanent_admin_phone
from app.core.config import get_settings
from app.core.rate_limit import is_rate_limited
from app.core.security import (
    create_access_token,
    generate_otp,
    generate_refresh_token,
    hash_token,
)
from app.integrations.email.provider import get_email_provider
from app.integrations.sms.provider import get_sms_provider
from app.models.user import DeviceLinkChallenge, OtpChallenge, Session, User, UserProfile, UserRole
from app.schemas.auth import (
    DeviceLinkCreateResponse,
    DeviceLinkStatusResponse,
    TokenResponse,
    UserResponse,
)

settings = get_settings()


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


async def request_otp(db: AsyncSession, phone: str) -> dict:
    # Mock/dev: do not throttle demo chips — tunnel shares one public IP.
    if not settings.otp_mock_mode and await is_rate_limited(
        f"otp:{phone}", settings.rate_limit_otp_per_hour, 3600
    ):
        raise HTTPException(status_code=429, detail="Too many OTP requests. Try later.")

    code = settings.otp_mock_code if settings.otp_mock_mode else generate_otp()
    challenge = OtpChallenge(
        phone=phone,
        email=None,
        channel="PHONE",
        code_hash=hash_token(code),
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=settings.otp_expire_seconds),
    )
    db.add(challenge)
    await db.flush()
    try:
        await get_sms_provider().send_otp(phone, code)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "message": "OTP sent",
        "expires_in": settings.otp_expire_seconds,
    }


async def request_email_otp(db: AsyncSession, email: str) -> dict:
    email = normalize_email(email)
    if not email or "@" not in email:
        raise HTTPException(status_code=400, detail="Valid email is required")

    if not settings.otp_mock_mode and await is_rate_limited(
        f"otp-email:{email}", settings.rate_limit_otp_per_hour, 3600
    ):
        raise HTTPException(status_code=429, detail="Too many OTP requests. Try later.")

    code = settings.otp_mock_code if settings.otp_mock_mode else generate_otp()
    challenge = OtpChallenge(
        phone=None,
        email=email,
        channel="EMAIL",
        code_hash=hash_token(code),
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=settings.otp_expire_seconds),
    )
    db.add(challenge)
    await db.flush()
    try:
        await get_email_provider().send_otp(email, code)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {
        "message": "OTP sent",
        "expires_in": settings.otp_expire_seconds,
    }


async def verify_otp(
    db: AsyncSession,
    *,
    phone: str,
    code: str,
    device_name: str | None,
    device_id: str | None,
    ip_address: str | None = None,
) -> TokenResponse:
    challenge = await _latest_open_challenge(db, phone=phone, email=None)
    await _consume_otp_challenge(db, challenge, code)

    user_result = await db.execute(
        select(User).options(selectinload(User.profile)).where(User.phone == phone)
    )
    user = user_result.scalar_one_or_none()
    is_new = False
    if user is None:
        is_new = True
        role = (
            UserRole.ADMIN.value
            if phone == settings.admin_bootstrap_phone or is_permanent_admin_phone(phone)
            else UserRole.CUSTOMER.value
        )
        user = User(phone=phone, phone_verified=True, role=role)
        db.add(user)
        await db.flush()
        db.add(UserProfile(user_id=user.id))
        await db.flush()
        await db.refresh(user, attribute_names=["profile"])
    else:
        user.phone_verified = True
    _grant_permanent_admin(user)
    from app.services import account as account_service

    await account_service.apply_login_status_rules(db, user)

    return await issue_session(
        db,
        user,
        device_name=device_name,
        device_id=device_id,
        ip_address=ip_address,
        is_new_user=is_new,
    )


async def verify_email_otp(
    db: AsyncSession,
    *,
    email: str,
    code: str,
    device_name: str | None,
    device_id: str | None,
    ip_address: str | None = None,
) -> TokenResponse:
    email = normalize_email(email)
    challenge = await _latest_open_challenge(db, phone=None, email=email)
    await _consume_otp_challenge(db, challenge, code)

    user_result = await db.execute(
        select(User).options(selectinload(User.profile)).where(User.email == email)
    )
    user = user_result.scalar_one_or_none()
    is_new = False
    if user is None:
        is_new = True
        user = User(
            phone=None,
            email=email,
            email_verified=True,
            phone_verified=False,
            role=UserRole.CUSTOMER.value,
        )
        db.add(user)
        await db.flush()
        db.add(UserProfile(user_id=user.id))
        await db.flush()
        await db.refresh(user, attribute_names=["profile"])
    else:
        user.email = email
        user.email_verified = True
    from app.services import account as account_service

    await account_service.apply_login_status_rules(db, user)

    return await issue_session(
        db,
        user,
        device_name=device_name,
        device_id=device_id,
        ip_address=ip_address,
        is_new_user=is_new,
    )


async def _latest_open_challenge(
    db: AsyncSession, *, phone: str | None, email: str | None
) -> OtpChallenge:
    q = select(OtpChallenge).where(OtpChallenge.consumed_at.is_(None))
    if phone is not None:
        q = q.where(OtpChallenge.phone == phone, OtpChallenge.channel == "PHONE")
    elif email is not None:
        q = q.where(OtpChallenge.email == email, OtpChallenge.channel == "EMAIL")
    else:
        raise HTTPException(status_code=400, detail="No OTP requested")
    result = await db.execute(q.order_by(OtpChallenge.created_at.desc()).limit(1))
    challenge = result.scalar_one_or_none()
    if challenge is None:
        raise HTTPException(status_code=400, detail="No OTP requested")
    return challenge


async def _consume_otp_challenge(
    db: AsyncSession, challenge: OtpChallenge, code: str
) -> None:
    now = datetime.now(timezone.utc)
    expires = challenge.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < now:
        raise HTTPException(status_code=400, detail="OTP expired")
    if challenge.attempts >= 5:
        raise HTTPException(status_code=400, detail="Too many attempts")

    challenge.attempts += 1
    if hash_token(code) != challenge.code_hash:
        await db.flush()
        raise HTTPException(status_code=400, detail="Invalid OTP")

    challenge.consumed_at = datetime.now(timezone.utc)


async def issue_session(
    db: AsyncSession,
    user: User,
    *,
    device_name: str | None,
    device_id: str | None,
    ip_address: str | None = None,
    is_new_user: bool = False,
) -> TokenResponse:
    _grant_permanent_admin(user)
    refresh = generate_refresh_token()
    session = Session(
        user_id=user.id,
        refresh_token_hash=hash_token(refresh),
        device_name=device_name,
        device_id=device_id,
        ip_address=ip_address,
        expires_at=datetime.now(timezone.utc)
        + timedelta(days=settings.refresh_token_expire_days),
    )
    db.add(session)
    await db.flush()
    if user.profile is None:
        await db.refresh(user, attribute_names=["profile"])
    return TokenResponse(
        access_token=create_access_token(user.id, role=user.role),
        refresh_token=refresh,
        is_new_user=is_new_user,
        user=UserResponse.model_validate(user),
    )


async def refresh_tokens(db: AsyncSession, refresh_token: str) -> TokenResponse:
    token_hash = hash_token(refresh_token)
    result = await db.execute(
        select(Session)
        .where(Session.refresh_token_hash == token_hash, Session.revoked_at.is_(None))
        .options(selectinload(Session.user).selectinload(User.profile))
    )
    session = result.scalar_one_or_none()
    if session is None:
        # A refresh token that was already rotated means the old copy leaked.
        stolen = await db.scalar(select(Session).where(Session.refresh_token_hash == token_hash))
        if stolen is not None and stolen.revoked_at is not None:
            now = datetime.now(timezone.utc)
            await db.execute(
                update(Session)
                .where(Session.user_id == stolen.user_id, Session.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            await db.flush()
        raise HTTPException(status_code=401, detail="Invalid refresh token")
    expires = session.expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires is None or expires < datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Invalid refresh token")

    user = session.user
    _grant_permanent_admin(user)
    if user.status != "ACTIVE":
        raise HTTPException(status_code=401, detail="User inactive")
    # Rotate refresh token
    session.revoked_at = datetime.now(timezone.utc)
    new_refresh = generate_refresh_token()
    db.add(
        Session(
            user_id=user.id,
            refresh_token_hash=hash_token(new_refresh),
            device_name=session.device_name,
            device_id=session.device_id,
            expires_at=datetime.now(timezone.utc)
            + timedelta(days=settings.refresh_token_expire_days),
        )
    )
    await db.flush()
    return TokenResponse(
        access_token=create_access_token(user.id, role=user.role),
        refresh_token=new_refresh,
        user=UserResponse.model_validate(user),
    )


def _grant_permanent_admin(user: User) -> None:
    """Keep the permanent super-admin phone on ADMIN, including after a role change."""
    if not is_permanent_admin_phone(user.phone):
        return
    user.role = UserRole.ADMIN.value
    user.status = "ACTIVE"


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def extract_device_link_token(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        raise HTTPException(status_code=400, detail="This code is invalid or expired")
    parsed = urlparse(s)
    qs = parse_qs(parsed.query)
    if qs.get("k"):
        return qs["k"][0].strip()
    if parsed.scheme in {"http", "https", "wamu"}:
        raise HTTPException(status_code=400, detail="This code is invalid or expired")
    return s


async def create_device_link(
    db: AsyncSession, *, user: User, origin: str
) -> DeviceLinkCreateResponse:
    now = datetime.now(timezone.utc)
    existing = await db.execute(
        select(DeviceLinkChallenge).where(
            DeviceLinkChallenge.user_id == user.id,
            DeviceLinkChallenge.consumed_at.is_(None),
            DeviceLinkChallenge.expires_at > now,
        )
    )
    for row in existing.scalars():
        row.consumed_at = now

    raw = generate_refresh_token()
    expires = now + timedelta(seconds=settings.device_link_expire_seconds)
    challenge = DeviceLinkChallenge(
        user_id=user.id,
        token_hash=hash_token(raw),
        expires_at=expires,
    )
    db.add(challenge)
    await db.flush()
    qr = f"{origin.rstrip('/')}/link?k={raw}"
    return DeviceLinkCreateResponse(
        id=challenge.id,
        qr=qr,
        expires_in=settings.device_link_expire_seconds,
        expires_at=expires,
    )


async def device_link_status(
    db: AsyncSession, *, user: User, link_id: UUID
) -> DeviceLinkStatusResponse:
    challenge = await db.get(DeviceLinkChallenge, link_id)
    if challenge is None or challenge.user_id != user.id:
        raise HTTPException(status_code=404, detail="Link not found")
    now = datetime.now(timezone.utc)
    if challenge.consumed_at is not None:
        status_s = "claimed"
    elif _aware(challenge.expires_at) < now:
        status_s = "expired"
    else:
        status_s = "pending"
    return DeviceLinkStatusResponse(
        id=challenge.id,
        status=status_s,
        device_name=challenge.claimed_device_name,
        expires_at=_aware(challenge.expires_at),
    )


async def revoke_device_links(db: AsyncSession, *, user: User) -> None:
    now = datetime.now(timezone.utc)
    result = await db.execute(
        select(DeviceLinkChallenge).where(
            DeviceLinkChallenge.user_id == user.id,
            DeviceLinkChallenge.consumed_at.is_(None),
        )
    )
    for row in result.scalars():
        row.consumed_at = now


async def claim_device_link(
    db: AsyncSession,
    *,
    token: str,
    device_name: str | None,
    device_id: str | None,
    ip_address: str | None,
) -> TokenResponse:
    raw = extract_device_link_token(token)
    token_hash = hash_token(raw)
    result = await db.execute(
        select(DeviceLinkChallenge).where(DeviceLinkChallenge.token_hash == token_hash)
    )
    challenge = result.scalar_one_or_none()
    now = datetime.now(timezone.utc)
    if (
        challenge is None
        or challenge.consumed_at is not None
        or _aware(challenge.expires_at) < now
    ):
        raise HTTPException(status_code=400, detail="This code is invalid or expired")

    challenge.consumed_at = now
    challenge.claimed_device_name = (device_name or "New device")[:255]
    user_result = await db.execute(
        select(User).options(selectinload(User.profile)).where(User.id == challenge.user_id)
    )
    user = user_result.scalar_one_or_none()
    if user is None or user.status != "ACTIVE":
        raise HTTPException(status_code=400, detail="This code is invalid or expired")
    return await issue_session(
        db,
        user,
        device_name=device_name,
        device_id=device_id,
        ip_address=ip_address,
        is_new_user=False,
    )

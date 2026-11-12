"""Email provider abstraction — mock for tests/staging; Resend when configured."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

RESEND_API_URL = "https://api.resend.com/emails"


class EmailProvider(ABC):
    @abstractmethod
    async def send_otp(self, email: str, code: str) -> None:
        ...


class MockEmailProvider(EmailProvider):
    """Test / staging double. Does not send mail and does not log the code."""

    async def send_otp(self, email: str, code: str) -> None:
        _ = code
        logger.info("MOCK email OTP skipped for %s (no email sent)", email)


class ResendEmailProvider(EmailProvider):
    """Resend HTTP API — never logs the OTP code."""

    def __init__(self, *, api_key: str, from_address: str) -> None:
        self._api_key = api_key
        self._from = from_address

    async def send_otp(self, email: str, code: str) -> None:
        subject = "Your Wamu verification code"
        text = (
            f"Your Wamu code is {code}. It expires in a few minutes. "
            "Do not share it with anyone."
        )
        html = (
            "<p>Your Wamu verification code is:</p>"
            f"<p style=\"font-size:24px;font-weight:700;letter-spacing:4px\">{code}</p>"
            "<p>It expires in a few minutes. Do not share it.</p>"
        )
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(
                RESEND_API_URL,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "from": self._from,
                    "to": [email],
                    "subject": subject,
                    "text": text,
                    "html": html,
                },
            )
        if response.status_code >= 400:
            logger.error("Resend email failed http=%s", response.status_code)
            raise RuntimeError("Email delivery failed")


def get_email_provider() -> EmailProvider:
    settings = get_settings()
    provider = (settings.email_provider or "mock").strip().lower()
    if settings.otp_mock_mode or provider == "mock":
        return MockEmailProvider()
    if provider == "resend":
        key = (settings.resend_api_key or "").strip()
        from_addr = (settings.email_from or "").strip()
        if not key or not from_addr:
            raise RuntimeError(
                "EMAIL_PROVIDER=resend requires RESEND_API_KEY and EMAIL_FROM"
            )
        return ResendEmailProvider(api_key=key, from_address=from_addr)
    raise RuntimeError(f"Unknown EMAIL_PROVIDER={provider!r}")

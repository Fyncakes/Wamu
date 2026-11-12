"""Transactional email providers (OTP signup)."""

from app.integrations.email.provider import get_email_provider

__all__ = ["get_email_provider"]

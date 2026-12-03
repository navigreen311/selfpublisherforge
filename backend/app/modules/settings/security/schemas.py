"""Schemas for the settings security routes (P-01)."""

from pydantic import BaseModel, Field


class Disable2FARequest(BaseModel):
    """Both factors are required to remove the second one.

    ``code``: a current TOTP code from the authenticator app, or an unused
    backup code.
    """

    password: str = Field(..., min_length=1, max_length=256)
    code: str = Field(..., min_length=6, max_length=32)


class Enable2FAResponse(BaseModel):
    """``otpauth_uri`` is rendered as a QR code by the client; ``qr_code_url``
    is the same URI, kept for older clients (it is not an image URL)."""

    secret: str
    otpauth_uri: str
    qr_code_url: str
    backup_codes: list[str] = Field(default_factory=list)

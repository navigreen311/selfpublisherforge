"""Pydantic request/response schemas for the authentication module."""

import re

from pydantic import BaseModel, EmailStr, Field, field_validator

# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    name: str = Field(..., min_length=1, max_length=255)
    org_name: str = Field(..., min_length=1, max_length=255)

    @field_validator("password")
    @classmethod
    def validate_password_strength(cls, v: str) -> str:
        if not re.search(r"[A-Z]", v):
            raise ValueError("Password must contain at least one uppercase letter")
        if not re.search(r"[a-z]", v):
            raise ValueError("Password must contain at least one lowercase letter")
        if not re.search(r"\d", v):
            raise ValueError("Password must contain at least one digit")
        if not re.search(r"[!@#$%^&*()_+\-=\[\]{};':\"\\|,.<>\/?`~]", v):
            raise ValueError("Password must contain at least one special character")
        return v


class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    mfa_code: str | None = None


class RefreshRequest(BaseModel):
    refresh_token: str


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def validate_password_strength(cls, v: str) -> str:
        if not re.search(r"[A-Z]", v):
            raise ValueError("Password must contain at least one uppercase letter")
        if not re.search(r"[a-z]", v):
            raise ValueError("Password must contain at least one lowercase letter")
        if not re.search(r"\d", v):
            raise ValueError("Password must contain at least one digit")
        if not re.search(r"[!@#$%^&*()_+\-=\[\]{};':\"\\|,.<>\/?`~]", v):
            raise ValueError("Password must contain at least one special character")
        return v


class VerifyEmailRequest(BaseModel):
    token: str


class MFAVerifyRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=6)


class MFADisableRequest(BaseModel):
    """Turning MFA off needs both factors: the password and a current code.

    ``code`` is a TOTP code from the authenticator app, or one unused backup
    code. Without it, anyone holding a stolen session plus the password could
    strip the second factor.
    """

    password: str = Field(..., min_length=1, max_length=256)
    code: str = Field(..., min_length=6, max_length=32)


# ---------------------------------------------------------------------------
# Responses
# ---------------------------------------------------------------------------


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class MFASetupResponse(BaseModel):
    """``otpauth_uri`` is what an authenticator app scans: the client renders
    it as a QR code. ``qr_code_url`` carries the same otpauth URI and is kept
    for older clients; it is not an image URL."""

    secret: str
    otpauth_uri: str
    qr_code_url: str
    backup_codes: list[str]


class MFARequiredResponse(BaseModel):
    """Returned when login credentials are valid but MFA verification is needed."""

    mfa_required: bool = True
    mfa_token: str  # short-lived token to pass back with the TOTP code


class UserResponse(BaseModel):
    id: str
    email: str
    name: str
    org_id: str
    role: str
    email_verified: bool
    mfa_enabled: bool


# ---------------------------------------------------------------------------
# OAuth
# ---------------------------------------------------------------------------


class OAuthAuthorizationURL(BaseModel):
    """Response containing the OAuth provider authorization URL."""

    authorization_url: str
    provider: str


class OAuthCallbackRequest(BaseModel):
    """Query parameters from the OAuth callback."""

    code: str
    state: str | None = None

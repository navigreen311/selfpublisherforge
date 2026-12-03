"""Request/response schemas for integration connections.

No response model carries a credential: connections expose only ``hint`` (the
last four characters of the primary key) and test metadata.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, field_validator

MAX_CREDENTIAL_LENGTH = 512


class ConnectRequest(BaseModel):
    credentials: dict[str, str] = Field(..., description="Provider-specific credential fields; write-only.")

    @field_validator("credentials")
    @classmethod
    def _bounded(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 10:
            raise ValueError("too many credential fields")
        cleaned: dict[str, str] = {}
        for key, raw in value.items():
            item = raw.strip()
            if len(key) > 64 or len(item) > MAX_CREDENTIAL_LENGTH:
                raise ValueError("credential field too long")
            if any(ord(ch) < 32 for ch in item):
                raise ValueError("credential values may not contain control characters")
            cleaned[key] = item
        return cleaned

    def __repr__(self) -> str:  # never let a credential reach a log line via repr()
        return f"ConnectRequest(fields={sorted(self.credentials)})"

    __str__ = __repr__


class CredentialField(BaseModel):
    name: str
    label: str
    secret: bool


class IntegrationOut(BaseModel):
    id: str
    name: str
    category: str
    description: str
    docs_url: str | None = None
    scope: str  # "platform" (env-configured, read-only) | "organization" (connect/disconnect)
    configured: bool
    connected: bool = False
    hint: str | None = None
    connected_at: datetime | None = None
    last_tested_at: datetime | None = None
    last_test_ok: bool | None = None
    last_test_message: str | None = None
    test_supported: bool = False
    fields: list[CredentialField] = []


class IntegrationsStatusOut(BaseModel):
    integrations: list[IntegrationOut]


class TestConnectionOut(BaseModel):
    provider: str
    supported: bool
    ok: bool | None
    message: str
    tested_at: datetime | None = None

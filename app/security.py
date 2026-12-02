"""Token roles, Fernet encryption, and log redaction."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from cryptography.fernet import Fernet
from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import get_settings

_LABELED_SECRET = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key|private[_-]?key)\b\s*[:=]\s*\S+"
)
_bearer = HTTPBearer(auto_error=False)
_ACTOR = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


@dataclass(frozen=True)
class Principal:
    role: str
    actor: str


def fernet() -> Fernet:
    return Fernet(get_settings().secret_key.encode())


def encrypt(value: str) -> str:
    return fernet().encrypt(value.encode()).decode()


def decrypt(value: str) -> str:
    return fernet().decrypt(value.encode()).decode()


def redact(message: str, secrets: Iterable[str] | None = None) -> str:
    """Remove labeled secrets and any exact secret values from a log line."""

    text = _LABELED_SECRET.sub(lambda match: f"{match.group(1)}=[REDACTED]", message)
    for secret in secrets or []:
        if secret and len(secret) >= 4:
            text = text.replace(secret, "[REDACTED]")
    return text[:2000]


def get_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    x_actor: str | None = Header(default=None, alias="X-Actor"),
) -> Principal:
    if credentials is None or not credentials.credentials:
        raise HTTPException(status_code=401, detail="Missing token")
    token = credentials.credentials
    settings = get_settings()
    if token == settings.admin_token:
        role = "admin"
    elif token == settings.operator_token:
        role = "operator"
    else:
        raise HTTPException(status_code=401, detail="Invalid token")
    actor = x_actor or role
    if not _ACTOR.match(actor):
        raise HTTPException(status_code=400, detail="Invalid actor")
    return Principal(role=role, actor=actor)


def require_admin(principal: Principal) -> Principal:
    if principal.role != "admin":
        raise HTTPException(status_code=403, detail="Admin role required")
    return principal

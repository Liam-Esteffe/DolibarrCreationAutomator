"""Request and response bodies. Response models never include secrets."""

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)"
    r"(\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
HOST_RE = re.compile(
    r"^(localhost|(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)"
    r"|(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?))*)$"
)
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
MODULE_RE = re.compile(r"^mod[A-Za-z0-9_]{1,40}$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{1,62}$")
ADMIN_USER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{2,31}$")
IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")


def normalize_modules(modules: list[str]) -> list[str]:
    cleaned: list[str] = []
    for item in modules:
        name = item.strip()
        if not MODULE_RE.match(name):
            raise ValueError(f"invalid module name: {name!r}")
        if name not in cleaned:
            cleaned.append(name)
    if len(cleaned) > 30:
        raise ValueError("too many modules")
    return cleaned


class ServerCreate(BaseModel):
    name: str
    hostname: str
    ssh_user: str
    ssh_port: int = Field(default=22, ge=1, le=65535)
    driver: str = "local"
    ssh_private_key: str | None = None

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        if not NAME_RE.match(value):
            raise ValueError("invalid server name")
        return value

    @field_validator("hostname")
    @classmethod
    def check_hostname(cls, value: str) -> str:
        value = value.strip().lower()
        if not HOST_RE.match(value):
            raise ValueError("invalid hostname")
        return value

    @field_validator("ssh_user")
    @classmethod
    def check_user(cls, value: str) -> str:
        if not USER_RE.match(value):
            raise ValueError("invalid ssh user")
        return value

    @field_validator("driver")
    @classmethod
    def check_driver(cls, value: str) -> str:
        if value not in ("local", "ssh"):
            raise ValueError("driver must be local or ssh")
        return value

    @field_validator("ssh_private_key")
    @classmethod
    def check_key(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if "\x00" in value or len(value) > 20000 or "PRIVATE KEY" not in value:
            raise ValueError("ssh key must be a PEM private key")
        return value


class HeartbeatIn(BaseModel):
    cpu_load: float = Field(ge=0, le=1000)
    disk_free_mb: int = Field(ge=0)
    status: str

    @field_validator("status")
    @classmethod
    def check_status(cls, value: str) -> str:
        if value not in ("online", "offline", "degraded"):
            raise ValueError("invalid status")
        return value


class InstanceCreate(BaseModel):
    server_id: str
    client_name: str = Field(min_length=1, max_length=120)
    domain: str
    dolibarr_version: str
    admin_username: str
    admin_password: str = Field(min_length=12, max_length=128)
    modules: list[str] = Field(default_factory=list)

    @field_validator("client_name")
    @classmethod
    def check_client(cls, value: str) -> str:
        if re.search(r"[\x00-\x1f]", value):
            raise ValueError("invalid client name")
        return value.strip()

    @field_validator("domain")
    @classmethod
    def check_domain(cls, value: str) -> str:
        value = value.strip().lower()
        if not DOMAIN_RE.match(value):
            raise ValueError("domain must be a DNS name")
        return value

    @field_validator("dolibarr_version")
    @classmethod
    def check_version(cls, value: str) -> str:
        if not VERSION_RE.match(value):
            raise ValueError("version must look like 21.0.1")
        return value

    @field_validator("admin_username")
    @classmethod
    def check_admin(cls, value: str) -> str:
        if not ADMIN_USER_RE.match(value):
            raise ValueError("invalid admin username")
        return value

    @field_validator("modules")
    @classmethod
    def check_modules(cls, value: list[str]) -> list[str]:
        return normalize_modules(value)


class VersionIn(BaseModel):
    dolibarr_version: str

    @field_validator("dolibarr_version")
    @classmethod
    def check_version(cls, value: str) -> str:
        if not VERSION_RE.match(value):
            raise ValueError("version must look like 21.0.1")
        return value


class ModulesIn(BaseModel):
    modules: list[str]

    @field_validator("modules")
    @classmethod
    def check_modules(cls, value: list[str]) -> list[str]:
        return normalize_modules(value)


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    type: str
    status: str
    progress: int
    instance_id: str | None
    server_id: str | None
    idempotency_key: str
    actor: str
    error: str | None
    attempts: int
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


class LogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    level: str
    message: str
    created_at: datetime


class EventOut(BaseModel):
    id: str
    instance_id: str | None
    server_id: str | None
    task_id: str | None
    action: str
    status: str
    actor: str
    summary: str
    created_at: datetime
    finished_at: datetime | None
    logs: list[LogOut]


class ServerOut(BaseModel):
    id: str
    name: str
    hostname: str
    ssh_user: str
    ssh_port: int
    driver: str
    status: str
    cpu_load: float | None
    disk_free_mb: int | None
    instance_count: int
    last_seen_at: datetime | None
    created_at: datetime


class InstanceOut(BaseModel):
    id: str
    server_id: str
    client_name: str
    domain: str
    dolibarr_version: str
    status: str
    admin_username: str
    db_name: str
    modules: list[str]
    created_at: datetime
    updated_at: datetime
    active_task: TaskOut | None = None


class BackupOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    instance_id: str
    status: str
    location: str
    size_bytes: int
    created_at: datetime
    finished_at: datetime | None = None


def check_idempotency_key(value: str | None) -> str:
    if value is None or not IDEMPOTENCY_RE.match(value):
        raise ValueError("Idempotency-Key must be 8 to 128 characters of letters, digits, or . _ : -")
    return value

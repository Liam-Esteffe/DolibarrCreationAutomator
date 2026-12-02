"""Enqueue work and apply a finished task to the database."""

import os
import secrets as secrets_module
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Backup, Event, EventLog, Instance, Server, Task, new_id, utcnow
from app.provisioning import STEP_PROGRESS, ProvisionError, data_root, run_deploy
from app.schemas import HeartbeatIn, InstanceCreate, ModulesIn, ServerCreate, VersionIn
from app.security import Principal, decrypt, encrypt, redact

TRANSITIONS = {
    "start": {"stopped", "suspended"},
    "stop": {"running", "suspended"},
    "suspend": {"running"},
    "update": {"running", "stopped", "suspended"},
    "backup": {"running", "stopped", "suspended"},
    "restore": {"stopped"},
    "install_modules": {"running", "stopped", "suspended"},
}

SUMMARIES = {
    "provision": "Déploiement de {domain}",
    "retry": "Nouvelle tentative de déploiement de {domain}",
    "start": "Démarrage de {domain}",
    "stop": "Arrêt de {domain}",
    "suspend": "Suspension de {domain}",
    "update": "Mise à jour de {domain}",
    "backup": "Sauvegarde de {domain}",
    "restore": "Restauration de {domain}",
    "install_modules": "Mise à jour des modules de {domain}",
}


class OperationError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def db_name_for(domain: str) -> str:
    slug = "".join(char if char.isalnum() else "_" for char in domain).strip("_")
    return f"doli_{slug}"[:63]


def refresh_instance_count(session: Session, server_id: str) -> None:
    count = session.scalar(select(func.count()).select_from(Instance).where(Instance.server_id == server_id))
    server = session.get(Server, server_id)
    if server is not None:
        server.instance_count = int(count or 0)


def active_task(session: Session, instance_id: str) -> Task | None:
    return session.scalar(
        select(Task).where(Task.instance_id == instance_id, Task.status.in_(("queued", "running")))
    )


def _event_for(session: Session, task_id: str) -> Event | None:
    return session.scalar(select(Event).where(Event.task_id == task_id))


def _add_log(session: Session, event: Event | None, level: str, message: str, secret_values: list[str]) -> None:
    if event is None:
        return
    session.add(
        EventLog(
            event_id=event.id,
            level=level,
            message=redact(message, secret_values),
        )
    )


def _secret_values(instance: Instance | None) -> list[str]:
    if instance is None:
        return []
    values: list[str] = []
    for stored in (instance.admin_password_encrypted, instance.db_password_encrypted):
        try:
            values.append(decrypt(stored))
        except Exception:
            continue
    return values


def _constraint_name(exc: IntegrityError) -> str:
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    return getattr(diag, "constraint_name", "") or ""


def find_task_by_key(session: Session, key: str) -> Task | None:
    return session.scalar(select(Task).where(Task.idempotency_key == key))


def create_server(session: Session, body: ServerCreate) -> tuple[Server, bool]:
    existing = session.scalar(select(Server).where(Server.name == body.name))
    if existing is not None:
        if existing.hostname == body.hostname and existing.driver == body.driver and existing.ssh_port == body.ssh_port:
            return existing, False
        raise OperationError(409, "A server with this name already exists")
    server = Server(
        name=body.name,
        hostname=body.hostname,
        ssh_user=body.ssh_user,
        ssh_port=body.ssh_port,
        driver=body.driver,
        ssh_private_key_encrypted=encrypt(body.ssh_private_key) if body.ssh_private_key else None,
        status="unknown",
        instance_count=0,
    )
    session.add(server)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        existing = session.scalar(select(Server).where(Server.name == body.name))
        if existing is not None and existing.hostname == body.hostname:
            return existing, False
        raise OperationError(409, "A server with this name already exists") from exc
    return server, True


def delete_server(session: Session, server_id: str) -> None:
    server = session.get(Server, server_id)
    if server is None:
        raise OperationError(404, "Server not found")
    count = session.scalar(select(func.count()).select_from(Instance).where(Instance.server_id == server.id))
    if count:
        raise OperationError(409, "Server still has instances")
    session.delete(server)
    session.commit()


def record_heartbeat(session: Session, server_id: str, body: HeartbeatIn) -> Server:
    server = session.get(Server, server_id)
    if server is None:
        raise OperationError(404, "Server not found")
    server.cpu_load = body.cpu_load
    server.disk_free_mb = body.disk_free_mb
    server.status = body.status
    server.last_seen_at = utcnow()
    refresh_instance_count(session, server.id)
    session.commit()
    return server


def probe_server(session: Session, server_id: str) -> Server:
    server = session.get(Server, server_id)
    if server is None:
        raise OperationError(404, "Server not found")
    if server.driver != "local":
        raise OperationError(501, "Probing an SSH server is not available in this environment")
    load = os.getloadavg()[0]
    usage = os.statvfs(data_root())
    free_mb = int((usage.f_bavail * usage.f_frsize) / (1024 * 1024))
    server.cpu_load = float(load)
    server.disk_free_mb = free_mb
    server.status = "online" if free_mb >= 1024 else "degraded"
    server.last_seen_at = utcnow()
    refresh_instance_count(session, server.id)
    session.commit()
    return server


def _enqueue(
    session: Session,
    *,
    instance: Instance,
    task_type: str,
    actor: str,
    idempotency_key: str,
    payload: dict,
    summary: str,
) -> tuple[Task, bool]:
    existing = find_task_by_key(session, idempotency_key)
    if existing is not None:
        if existing.type != task_type or existing.instance_id != instance.id:
            raise OperationError(409, "Idempotency key already used for another operation")
        return existing, False
    task = Task(
        id=new_id(),
        type=task_type,
        instance_id=instance.id,
        server_id=instance.server_id,
        idempotency_key=idempotency_key,
        status="queued",
        progress=0,
        payload=payload,
        actor=actor,
    )
    event = Event(
        id=new_id(),
        instance_id=instance.id,
        server_id=instance.server_id,
        task_id=task.id,
        action=task_type,
        status="running",
        actor=actor,
        summary=summary,
    )
    session.add(task)
    try:
        # Insert the task before the event so the foreign key is visible.
        session.flush()
        session.add(event)
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        existing = find_task_by_key(session, idempotency_key)
        if existing is not None:
            if existing.type != task_type or existing.instance_id != instance.id:
                raise OperationError(409, "Idempotency key already used for another operation") from exc
            return existing, False
        constraint = _constraint_name(exc)
        if constraint == "uq_task_active_instance":
            raise OperationError(409, "A task is already active for this instance") from exc
        raise OperationError(409, "Could not enqueue the task") from exc
    return task, True


def create_instance(
    session: Session,
    body: InstanceCreate,
    principal: Principal,
    idempotency_key: str,
) -> tuple[Task, Instance, bool]:
    existing = find_task_by_key(session, idempotency_key)
    if existing is not None:
        if existing.type != "provision" or existing.instance_id is None:
            raise OperationError(409, "Idempotency key already used for another operation")
        instance = session.get(Instance, existing.instance_id)
        if instance is None:
            raise OperationError(409, "Idempotency key already used for another operation")
        return existing, instance, False
    server = session.get(Server, body.server_id)
    if server is None:
        raise OperationError(404, "Server not found")
    if server.driver != "local":
        raise OperationError(400, "This environment executes the local driver only")
    db_password = secrets_module.token_urlsafe(24)
    instance = Instance(
        id=new_id(),
        server_id=server.id,
        client_name=body.client_name,
        domain=body.domain,
        dolibarr_version=body.dolibarr_version,
        status="provisioning",
        admin_username=body.admin_username,
        admin_password_encrypted=encrypt(body.admin_password),
        db_name=db_name_for(body.domain),
        db_password_encrypted=encrypt(db_password),
        modules=list(body.modules),
    )
    session.add(instance)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise OperationError(409, "An instance with this domain already exists") from exc
    task, created = _enqueue(
        session,
        instance=instance,
        task_type="provision",
        actor=principal.actor,
        idempotency_key=idempotency_key,
        payload={"domain": instance.domain},
        summary=SUMMARIES["provision"].format(domain=instance.domain),
    )
    if not created:
        session.rollback()
        raise OperationError(409, "Idempotency key already used for another operation")
    return task, instance, True


def retry_instance(session: Session, instance_id: str, principal: Principal, idempotency_key: str) -> tuple[Task, Instance, bool]:
    instance = session.get(Instance, instance_id)
    if instance is None:
        raise OperationError(404, "Instance not found")
    existing = find_task_by_key(session, idempotency_key)
    if existing is not None:
        if existing.type != "provision" or existing.instance_id != instance.id:
            raise OperationError(409, "Idempotency key already used for another operation")
        return existing, instance, False
    if instance.status != "error":
        raise OperationError(409, "Only a failed instance can be retried")
    if active_task(session, instance.id) is not None:
        raise OperationError(409, "A task is already active for this instance")
    instance.status = "provisioning"
    instance.updated_at = utcnow()
    task, created = _enqueue(
        session,
        instance=instance,
        task_type="provision",
        actor=principal.actor,
        idempotency_key=idempotency_key,
        payload={"domain": instance.domain},
        summary=SUMMARIES["retry"].format(domain=instance.domain),
    )
    return task, instance, created


def enqueue_action(
    session: Session,
    instance_id: str,
    task_type: str,
    principal: Principal,
    idempotency_key: str,
    payload: dict | None = None,
) -> tuple[Task, Instance, bool]:
    instance = session.get(Instance, instance_id)
    if instance is None:
        raise OperationError(404, "Instance not found")
    existing = find_task_by_key(session, idempotency_key)
    if existing is not None:
        if existing.type != task_type or existing.instance_id != instance.id:
            raise OperationError(409, "Idempotency key already used for another operation")
        return existing, instance, False
    if instance.status not in TRANSITIONS[task_type]:
        raise OperationError(409, f"Cannot {task_type} an instance in status {instance.status}")
    if task_type == "backup":
        backup = Backup(id=new_id(), instance_id=instance.id, status="running")
        session.add(backup)
        session.flush()
        payload = {"backup_id": backup.id}
    if task_type == "restore":
        backup_id = (payload or {}).get("backup_id")
        backup = session.get(Backup, backup_id)
        if backup is None or backup.instance_id != instance.id or backup.status != "succeeded":
            raise OperationError(404, "Backup not found")
    task, created = _enqueue(
        session,
        instance=instance,
        task_type=task_type,
        actor=principal.actor,
        idempotency_key=idempotency_key,
        payload=payload or {},
        summary=SUMMARIES[task_type].format(domain=instance.domain),
    )
    return task, instance, created


def enqueue_update(
    session: Session,
    instance_id: str,
    body: VersionIn,
    principal: Principal,
    idempotency_key: str,
) -> tuple[Task, Instance, bool]:
    return enqueue_action(
        session,
        instance_id,
        "update",
        principal,
        idempotency_key,
        {"dolibarr_version": body.dolibarr_version},
    )


def enqueue_modules(
    session: Session,
    instance_id: str,
    body: ModulesIn,
    principal: Principal,
    idempotency_key: str,
) -> tuple[Task, Instance, bool]:
    return enqueue_action(
        session,
        instance_id,
        "install_modules",
        principal,
        idempotency_key,
        {"modules": body.modules},
    )


def _argv_for(task: Task, instance: Instance, root: Path) -> list[str]:
    base = ["--domain", instance.domain, "--data-root", str(root)]
    if task.type == "provision":
        return [
            "provision",
            *base,
            "--version",
            instance.dolibarr_version,
            "--admin-user",
            instance.admin_username,
            "--modules",
            ",".join(instance.modules or []),
        ]
    if task.type == "update":
        return ["update", *base, "--version", str(task.payload["dolibarr_version"])]
    if task.type == "install_modules":
        return ["install-modules", *base, "--modules", ",".join(task.payload.get("modules") or [])]
    if task.type in {"backup", "restore"}:
        command = "backup" if task.type == "backup" else "restore"
        return [command, *base, "--backup-id", str(task.payload["backup_id"])]
    return [task.type, *base]


def _sync_from_disk(instance: Instance, root: Path) -> None:
    manifest_path = root / "instances" / instance.domain / "manifest.json"
    if not manifest_path.exists():
        return
    import json

    manifest = json.loads(manifest_path.read_text())
    instance.status = str(manifest.get("status") or instance.status)
    instance.dolibarr_version = str(manifest.get("version") or instance.dolibarr_version)
    instance.modules = list(manifest.get("modules") or [])
    instance.updated_at = utcnow()


def _sync_backup(session: Session, task: Task, instance: Instance, root: Path) -> None:
    if task.type != "backup":
        return
    backup = session.get(Backup, task.payload.get("backup_id"))
    if backup is None:
        return
    import json

    meta_path = root / "instances" / instance.domain / "backups" / backup.id / "META.json"
    if not meta_path.exists():
        return
    meta = json.loads(meta_path.read_text())
    backup.status = "succeeded"
    backup.size_bytes = int(meta.get("size_bytes") or 0)
    backup.location = f"instances/{instance.domain}/backups/{backup.id}"
    backup.finished_at = utcnow()


def execute_task(session: Session, task: Task) -> None:
    instance = session.get(Instance, task.instance_id) if task.instance_id else None
    if instance is None:
        raise ProvisionError("instance missing", permanent=True)
    server = session.get(Server, instance.server_id)
    if server is None or server.driver != "local":
        raise ProvisionError("SSH driver is registered but not executed by this environment", permanent=True)
    secret_values = _secret_values(instance)
    if len(secret_values) < 2:
        raise ProvisionError("stored credentials cannot be read", permanent=True)
    event = _event_for(session, task.id)
    root = data_root()

    def on_line(record: dict) -> None:
        step = str(record.get("step") or "output")
        status = str(record.get("status") or "info")
        detail = str(record.get("detail") or "")
        level = "error" if status == "error" else "info"
        _add_log(session, event, level, f"{step}: {detail}".strip(), secret_values)
        if status == "ok" and step in STEP_PROGRESS:
            task.progress = STEP_PROGRESS[step]
        session.commit()

    try:
        run_deploy(
            _argv_for(task, instance, root),
            admin_password=secret_values[0],
            db_password=secret_values[1],
            on_line=on_line,
        )
        _sync_from_disk(instance, root)
        _sync_backup(session, task, instance, root)
        refresh_instance_count(session, instance.server_id)
        session.commit()
    except Exception:
        session.rollback()
        raise


def rollback_provision(instance: Instance, secret_values: list[str]) -> str:
    root = data_root()
    try:
        run_deploy(
            ["destroy", "--domain", instance.domain, "--data-root", str(root)],
            admin_password=secret_values[0] if secret_values else "",
            db_password=secret_values[1] if len(secret_values) > 1 else "",
        )
    except ProvisionError as exc:
        return redact(f"rollback incomplete: {exc}", secret_values)
    return "rollback removed partial instance files"


def fail_task(session: Session, task_id: str, exc: Exception) -> None:
    task = session.get(Task, task_id)
    if task is None:
        return
    instance = session.get(Instance, task.instance_id) if task.instance_id else None
    secret_values = _secret_values(instance)
    permanent = getattr(exc, "permanent", True)
    message = redact(str(exc), secret_values)
    event = _event_for(session, task.id)
    _add_log(session, event, "error", message, secret_values)
    if not permanent and task.attempts < task.max_attempts:
        task.status = "queued"
        task.error = message
        session.commit()
        return
    task.status = "failed"
    task.error = message
    task.finished_at = utcnow()
    if event is not None:
        event.status = "failed"
        event.finished_at = utcnow()
    if instance is not None and task.type == "provision":
        note = rollback_provision(instance, secret_values)
        _add_log(session, event, "warning", note, secret_values)
        instance.status = "error"
        instance.updated_at = utcnow()
        refresh_instance_count(session, instance.server_id)
    if instance is not None and task.type == "backup":
        backup = session.get(Backup, (task.payload or {}).get("backup_id"))
        if backup is not None and backup.status == "running":
            backup.status = "failed"
            backup.finished_at = utcnow()
    session.commit()


def finish_task(session: Session, task_id: str) -> None:
    task = session.get(Task, task_id)
    if task is None:
        return
    task.status = "succeeded"
    task.progress = 100
    task.error = None
    task.finished_at = utcnow()
    event = _event_for(session, task.id)
    if event is not None:
        event.status = "succeeded"
        event.finished_at = utcnow()
    session.commit()

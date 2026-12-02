"""HTTP control plane and the small administration UI."""

import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, text
from sqlalchemy.orm import Session, selectinload

from app.db import Base, engine, get_session
from app.models import Backup, Event, Instance, Server, Task
from app.operations import (
    OperationError,
    active_task,
    create_instance,
    create_server,
    delete_server,
    enqueue_action,
    enqueue_modules,
    enqueue_update,
    probe_server,
    record_heartbeat,
    retry_instance,
)
from app.schemas import (
    BackupOut,
    EventOut,
    HeartbeatIn,
    InstanceCreate,
    InstanceOut,
    LogOut,
    ModulesIn,
    ServerCreate,
    ServerOut,
    TaskOut,
    VersionIn,
    check_idempotency_key,
)
from app.security import Principal, get_principal, require_admin
from app.worker import worker_loop
from app.config import get_settings

logger = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "static"
_worker_stop = threading.Event()
_worker_thread: threading.Thread | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    global _worker_thread
    if get_settings().embed_worker:
        _worker_stop.clear()
        _worker_thread = threading.Thread(target=worker_loop, args=(_worker_stop,), name="task-worker", daemon=True)
        _worker_thread.start()
    yield
    _worker_stop.set()
    if _worker_thread is not None:
        _worker_thread.join(timeout=5)


app = FastAPI(title="Dolibarr Automator", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def admin_principal(principal: Principal = Depends(get_principal)) -> Principal:
    return require_admin(principal)


def idempotency_key(value: str | None = Header(default=None, alias="Idempotency-Key")) -> str:
    try:
        return check_idempotency_key(value)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def call(action):
    try:
        return action()
    except OperationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def task_out(task: Task) -> dict:
    return TaskOut.model_validate(task).model_dump(mode="json")


def server_out(server: Server) -> dict:
    return ServerOut(
        id=server.id,
        name=server.name,
        hostname=server.hostname,
        ssh_user=server.ssh_user,
        ssh_port=server.ssh_port,
        driver=server.driver,
        status=server.status,
        cpu_load=server.cpu_load,
        disk_free_mb=server.disk_free_mb,
        instance_count=server.instance_count,
        last_seen_at=server.last_seen_at,
        created_at=server.created_at,
    ).model_dump(mode="json")


def instance_out(session: Session, instance: Instance) -> dict:
    current = active_task(session, instance.id)
    return InstanceOut(
        id=instance.id,
        server_id=instance.server_id,
        client_name=instance.client_name,
        domain=instance.domain,
        dolibarr_version=instance.dolibarr_version,
        status=instance.status,
        admin_username=instance.admin_username,
        db_name=instance.db_name,
        modules=list(instance.modules or []),
        created_at=instance.created_at,
        updated_at=instance.updated_at,
        active_task=TaskOut.model_validate(current) if current is not None else None,
    ).model_dump(mode="json")


def event_out(event: Event) -> dict:
    return EventOut(
        id=event.id,
        instance_id=event.instance_id,
        server_id=event.server_id,
        task_id=event.task_id,
        action=event.action,
        status=event.status,
        actor=event.actor,
        summary=event.summary,
        created_at=event.created_at,
        finished_at=event.finished_at,
        logs=[LogOut.model_validate(item) for item in event.logs],
    ).model_dump(mode="json")


def accepted(session: Session, task: Task, instance: Instance, created: bool) -> JSONResponse:
    body = {"task": task_out(task), "instance": instance_out(session, instance)}
    return JSONResponse(status_code=202 if created else 200, content=body)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/health")
def health(session: Session = Depends(get_session)) -> dict:
    try:
        session.execute(text("SELECT 1"))
    except Exception as exc:
        logger.warning("health check failed: %s", exc.__class__.__name__)
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ok", "service": "dolibarr-automator"}


@app.get("/api/me")
def me(principal: Principal = Depends(get_principal)) -> dict:
    return {"role": principal.role, "actor": principal.actor}


@app.get("/api/overview")
def overview(session: Session = Depends(get_session), _principal: Principal = Depends(get_principal)) -> dict:
    servers = session.scalars(select(Server).order_by(Server.created_at)).all()
    instances = session.scalars(select(Instance).order_by(Instance.created_at)).all()
    events = session.scalars(
        select(Event).options(selectinload(Event.logs)).order_by(Event.created_at.desc()).limit(100)
    ).all()
    backups = session.scalars(select(Backup).order_by(Backup.created_at.desc()).limit(100)).all()
    return {
        "servers": [server_out(item) for item in servers],
        "instances": [instance_out(session, item) for item in instances],
        "events": [event_out(item) for item in events],
        "backups": [BackupOut.model_validate(item).model_dump(mode="json") for item in backups],
    }


@app.post("/api/servers")
def post_server(
    body: ServerCreate,
    session: Session = Depends(get_session),
    principal: Principal = Depends(admin_principal),
):
    del principal
    server, created = call(lambda: create_server(session, body))
    return JSONResponse(status_code=201 if created else 200, content=server_out(server))


@app.delete("/api/servers/{server_id}")
def remove_server(
    server_id: str,
    session: Session = Depends(get_session),
    _principal: Principal = Depends(admin_principal),
) -> dict:
    call(lambda: delete_server(session, server_id))
    return {"status": "deleted"}


@app.post("/api/servers/{server_id}/heartbeat")
def heartbeat(
    server_id: str,
    body: HeartbeatIn,
    session: Session = Depends(get_session),
    _principal: Principal = Depends(get_principal),
) -> dict:
    server = call(lambda: record_heartbeat(session, server_id, body))
    return server_out(server)


@app.post("/api/servers/{server_id}/probe")
def probe(
    server_id: str,
    session: Session = Depends(get_session),
    _principal: Principal = Depends(get_principal),
) -> dict:
    server = call(lambda: probe_server(session, server_id))
    return server_out(server)


@app.post("/api/instances")
def post_instance(
    body: InstanceCreate,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    key: str = Depends(idempotency_key),
) -> JSONResponse:
    task, instance, created = call(lambda: create_instance(session, body, principal, key))
    return accepted(session, task, instance, created)


@app.post("/api/instances/{instance_id}/retry")
def post_retry(
    instance_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    key: str = Depends(idempotency_key),
) -> JSONResponse:
    task, instance, created = call(lambda: retry_instance(session, instance_id, principal, key))
    return accepted(session, task, instance, created)


def _action(session: Session, instance_id: str, task_type: str, principal: Principal, key: str, payload: dict | None = None):
    task, instance, created = call(
        lambda: enqueue_action(session, instance_id, task_type, principal, key, payload)
    )
    return accepted(session, task, instance, created)


@app.post("/api/instances/{instance_id}/start")
def post_start(
    instance_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    key: str = Depends(idempotency_key),
) -> JSONResponse:
    return _action(session, instance_id, "start", principal, key)


@app.post("/api/instances/{instance_id}/stop")
def post_stop(
    instance_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    key: str = Depends(idempotency_key),
) -> JSONResponse:
    return _action(session, instance_id, "stop", principal, key)


@app.post("/api/instances/{instance_id}/suspend")
def post_suspend(
    instance_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    key: str = Depends(idempotency_key),
) -> JSONResponse:
    return _action(session, instance_id, "suspend", principal, key)


@app.post("/api/instances/{instance_id}/update")
def post_update(
    instance_id: str,
    body: VersionIn,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    key: str = Depends(idempotency_key),
) -> JSONResponse:
    task, instance, created = call(lambda: enqueue_update(session, instance_id, body, principal, key))
    return accepted(session, task, instance, created)


@app.post("/api/instances/{instance_id}/backups")
def post_backup(
    instance_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    key: str = Depends(idempotency_key),
) -> JSONResponse:
    return _action(session, instance_id, "backup", principal, key)


@app.post("/api/instances/{instance_id}/backups/{backup_id}/restore")
def post_restore(
    instance_id: str,
    backup_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    key: str = Depends(idempotency_key),
) -> JSONResponse:
    return _action(session, instance_id, "restore", principal, key, {"backup_id": backup_id})


@app.post("/api/instances/{instance_id}/modules")
def post_modules(
    instance_id: str,
    body: ModulesIn,
    session: Session = Depends(get_session),
    principal: Principal = Depends(get_principal),
    key: str = Depends(idempotency_key),
) -> JSONResponse:
    task, instance, created = call(lambda: enqueue_modules(session, instance_id, body, principal, key))
    return accepted(session, task, instance, created)


@app.get("/api/instances/{instance_id}")
def get_instance(
    instance_id: str,
    session: Session = Depends(get_session),
    _principal: Principal = Depends(get_principal),
) -> dict:
    instance = session.get(Instance, instance_id)
    if instance is None:
        raise HTTPException(status_code=404, detail="Instance not found")
    return instance_out(session, instance)


@app.get("/api/tasks/{task_id}")
def get_task(
    task_id: str,
    session: Session = Depends(get_session),
    _principal: Principal = Depends(get_principal),
) -> dict:
    task = session.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task_out(task)

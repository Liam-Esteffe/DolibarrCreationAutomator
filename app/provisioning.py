"""Run the on-disk agent script. SSH is assembled but not executed here."""

import json
import os
import select
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

from app.config import get_settings

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "deploy_instance.py"

STEP_PROGRESS = {
    "validate": 5,
    "create_database": 20,
    "prepare_files": 35,
    "configure_vhost": 50,
    "issue_certificate": 65,
    "create_admin": 80,
    "enable_modules": 90,
    "start": 80,
    "stop": 80,
    "suspend": 80,
    "update": 80,
    "backup": 70,
    "restore": 80,
    "install_modules": 80,
    "destroy": 90,
}


class ProvisionError(Exception):
    def __init__(self, message: str, permanent: bool = True):
        super().__init__(message)
        self.permanent = permanent


def data_root() -> Path:
    raw = Path(get_settings().data_dir)
    if not raw.is_absolute():
        raw = REPO_ROOT / raw
    raw.mkdir(parents=True, exist_ok=True)
    return raw.resolve()


def build_ssh_command(
    *,
    user: str,
    host: str,
    port: int,
    key_path: str,
    remote_argv: list[str],
) -> list[str]:
    """Argv for a future remote agent. Callers must not pass this to a shell."""

    return [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-p",
        str(port),
        "-i",
        key_path,
        f"{user}@{host}",
        "--",
        *remote_argv,
    ]


def run_deploy(
    argv: list[str],
    *,
    admin_password: str = "",
    db_password: str = "",
    on_line: Callable[[dict], None] | None = None,
    timeout_seconds: int = 120,
) -> None:
    """Execute deploy_instance.py and stream JSON step records to on_line."""

    from app.security import redact

    secret_list = [item for item in (admin_password, db_password) if item]
    child_env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
        "DOLI_ENV": get_settings().env,
        "DOLI_INSTANCE_ADMIN_PASSWORD": admin_password,
        "DOLI_INSTANCE_DB_PASSWORD": db_password,
    }
    if get_settings().env == "test" and os.environ.get("DOLI_FAIL_STEP"):
        child_env["DOLI_FAIL_STEP"] = os.environ["DOLI_FAIL_STEP"]

    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), *argv],
        cwd=str(REPO_ROOT),
        env=child_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    collected: list[str] = []
    deadline = time.monotonic() + timeout_seconds
    code = 1
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProvisionError("deploy script timed out", permanent=True)
            ready, _, _ = select.select([proc.stdout], [], [], min(1.0, remaining))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            line = proc.stdout.readline()
            if line == "":
                break
            stripped = line.strip()
            if not stripped:
                continue
            safe = redact(stripped, secret_list)
            collected.append(safe)
            try:
                record = json.loads(safe)
            except json.JSONDecodeError:
                record = {"step": "output", "status": "info", "detail": safe}
            if on_line is not None:
                on_line(record)
        code = proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    if code != 0:
        tail = " | ".join(collected[-8:])
        raise ProvisionError(
            f"deploy script exited {code}: {tail}",
            permanent=code != 75,
        )

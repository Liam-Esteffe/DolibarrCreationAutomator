#!/usr/bin/env python3
"""Idempotent local agent for one Dolibarr instance.

The control plane runs this script on the machine that should hold the instance
files. In development that machine is the control plane itself. The script
prepares a private instance directory (database script, virtual host, a local
certificate, module list, and a secret file). It does not install Dolibarr,
reload nginx, or talk to a certificate authority.

Passwords are read from the environment, never from argv:

- DOLI_INSTANCE_ADMIN_PASSWORD
- DOLI_INSTANCE_DB_PASSWORD

Set DOLI_ENV=test and DOLI_FAIL_STEP=<step> to inject a failure. Any other
DOLI_ENV ignores DOLI_FAIL_STEP.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)"
    r"(\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
MODULE_RE = re.compile(r"^mod[A-Za-z0-9_]{1,40}$")
ADMIN_USER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{2,31}$")
BACKUP_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_LABELED_SECRET = re.compile(
    r"(?i)\b(password|passwd|secret|token|api[_-]?key|private[_-]?key)\b\s*[:=]\s*\S+"
)


class ScriptError(Exception):
    def __init__(self, step: str, detail: str, code: int = 1):
        super().__init__(detail)
        self.step = step
        self.detail = detail
        self.code = code


def redact(message: str) -> str:
    text = _LABELED_SECRET.sub(lambda match: f"{match.group(1)}=[REDACTED]", message)
    for name in ("DOLI_INSTANCE_ADMIN_PASSWORD", "DOLI_INSTANCE_DB_PASSWORD"):
        secret = os.environ.get(name) or ""
        if len(secret) >= 4:
            text = text.replace(secret, "[REDACTED]")
    return text


def emit(step: str, status: str, detail: str = "") -> None:
    record = {"step": step, "status": status, "detail": redact(detail)}
    print(json.dumps(record, ensure_ascii=True), flush=True)


def fail_if_injected(step: str) -> None:
    if os.environ.get("DOLI_ENV") == "test" and os.environ.get("DOLI_FAIL_STEP") == step:
        raise ScriptError(step, "injected failure")


def instance_dir(data_root: Path, domain: str) -> Path:
    root = data_root.resolve()
    path = (root / "instances" / domain).resolve()
    if path.parent != (root / "instances").resolve():
        raise ScriptError("validate", "domain escapes the data root")
    return path


def read_manifest(path: Path) -> dict | None:
    manifest_path = path / "manifest.json"
    if not manifest_path.exists():
        return None
    return json.loads(manifest_path.read_text())


def write_bytes(path: Path, content: str, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    os.chmod(path, mode)


def write_json(path: Path, payload: dict, mode: int = 0o644) -> None:
    write_bytes(path, json.dumps(payload, indent=2, sort_keys=True) + "\n", mode)


def db_name_for(domain: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", domain).strip("_")
    return f"doli_{slug}"[:63]


def parse_modules(raw: str) -> list[str]:
    modules: list[str] = []
    for item in raw.split(","):
        name = item.strip()
        if not name:
            continue
        if not MODULE_RE.match(name):
            raise ScriptError("validate", "invalid module name")
        if name not in modules:
            modules.append(name)
    if len(modules) > 30:
        raise ScriptError("validate", "too many modules")
    return modules


def require_password(name: str) -> str:
    value = os.environ.get(name) or ""
    if len(value) < 12:
        raise ScriptError("validate", f"{name} is missing")
    return value


def require_existing(path: Path) -> dict:
    manifest = read_manifest(path)
    if manifest is None or (path / ".partial").exists():
        raise ScriptError("validate", "instance is not fully provisioned")
    return manifest


def save_manifest(path: Path, manifest: dict) -> None:
    write_json(path / "manifest.json", manifest, 0o644)


def command_provision(path: Path, args: argparse.Namespace) -> None:
    emit("validate", "running")
    fail_if_injected("validate")
    if not VERSION_RE.match(args.version or ""):
        raise ScriptError("validate", "version must look like 21.0.1")
    if not ADMIN_USER_RE.match(args.admin_user or ""):
        raise ScriptError("validate", "invalid admin username")
    modules = parse_modules(args.modules or "")
    admin_password = require_password("DOLI_INSTANCE_ADMIN_PASSWORD")
    db_password = require_password("DOLI_INSTANCE_DB_PASSWORD")
    existing = read_manifest(path)
    if existing and existing.get("status") == "running" and not (path / ".partial").exists():
        if existing.get("version") == args.version and existing.get("modules") == modules:
            emit("validate", "ok", "unchanged")
            return
        raise ScriptError("validate", "instance already running; use update or install-modules")
    emit("validate", "ok", "accepted")

    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    (path / ".partial").write_text("partial\n", encoding="utf-8")
    manifest = {
        "domain": args.domain,
        "version": args.version,
        "status": "provisioning",
        "admin_username": args.admin_user,
        "modules": modules,
        "db_name": db_name_for(args.domain),
    }
    save_manifest(path, manifest)

    fail_if_injected("create_database")
    sql = (
        "-- Prepared for the target host. The local driver does not execute this file.\n"
        f"CREATE DATABASE {manifest['db_name']} CHARACTER SET utf8mb4;\n"
        "-- Database password is stored only in secrets.env.\n"
    )
    write_bytes(path / "database.sql", sql, 0o600)
    emit("create_database", "ok", f"prepared {manifest['db_name']}")

    fail_if_injected("prepare_files")
    landing = (
        "<!DOCTYPE html>\n"
        "<html lang=\"fr\"><head><meta charset=\"utf-8\"><title>Dolibarr</title></head>\n"
        f"<body><h1>{args.domain}</h1><p>Instance préparée, version {args.version}.</p></body></html>\n"
    )
    write_bytes(path / "public" / "index.html", landing, 0o644)
    conf = (
        "<?php\n"
        "// Stand-in Dolibarr config. Credentials stay in secrets.env (mode 0600).\n"
        f"// domain={args.domain} version={args.version} db={manifest['db_name']}\n"
    )
    write_bytes(path / "config" / "conf.php", conf, 0o600)
    emit("prepare_files", "ok", "wrote public files and config pointer")

    fail_if_injected("configure_vhost")
    vhost = (
        "# Stand-in virtual host. The local driver does not install or reload nginx.\n"
        "server {\n"
        "    listen 80;\n"
        f"    server_name {args.domain};\n"
        f"    root {path / 'public'};\n"
        "}\n"
    )
    write_bytes(path / "vhost.conf", vhost, 0o644)
    emit("configure_vhost", "ok", "wrote vhost.conf")

    fail_if_injected("issue_certificate")
    cert = path / "ssl" / "certificate.pem"
    key = path / "ssl" / "private.key"
    cert.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ed25519",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "365",
            "-nodes",
            "-subj",
            f"/CN={args.domain}",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise ScriptError("issue_certificate", "openssl failed")
    os.chmod(key, 0o600)
    os.chmod(cert, 0o644)
    emit("issue_certificate", "ok", "wrote a local self-signed certificate")

    fail_if_injected("create_admin")
    secret_body = (
        f"DOLI_ADMIN_USER={args.admin_user}\n"
        f"DOLI_ADMIN_PASSWORD={admin_password}\n"
        f"DOLI_DB_NAME={manifest['db_name']}\n"
        f"DOLI_DB_PASSWORD={db_password}\n"
    )
    write_bytes(path / "secrets.env", secret_body, 0o600)
    emit("create_admin", "ok", "stored admin and database credentials")

    fail_if_injected("enable_modules")
    write_json(path / "modules" / "enabled.json", {"modules": modules}, 0o644)
    emit("enable_modules", "ok", f"enabled {len(modules)} modules")

    manifest["status"] = "running"
    save_manifest(path, manifest)
    partial = path / ".partial"
    if partial.exists():
        partial.unlink()
    emit("provision", "ok", "instance files are ready")


def set_status(path: Path, target: str, allowed: set[str], step: str) -> None:
    manifest = require_existing(path)
    current = manifest.get("status")
    if current == target:
        emit(step, "ok", "unchanged")
        return
    if current not in allowed:
        raise ScriptError(step, f"cannot {step} from status {current}")
    manifest["status"] = target
    save_manifest(path, manifest)
    emit(step, "ok", target)


def command_start(path: Path, _args: argparse.Namespace) -> None:
    set_status(path, "running", {"stopped", "suspended"}, "start")


def command_stop(path: Path, _args: argparse.Namespace) -> None:
    set_status(path, "stopped", {"running", "suspended"}, "stop")


def command_suspend(path: Path, _args: argparse.Namespace) -> None:
    set_status(path, "suspended", {"running"}, "suspend")


def command_update(path: Path, args: argparse.Namespace) -> None:
    if not VERSION_RE.match(args.version or ""):
        raise ScriptError("update", "version must look like 21.0.1")
    manifest = require_existing(path)
    if manifest.get("status") not in {"running", "stopped", "suspended"}:
        raise ScriptError("update", "instance is not ready to update")
    if manifest.get("version") == args.version:
        emit("update", "ok", "unchanged")
        return
    manifest["previous_version"] = manifest.get("version")
    manifest["version"] = args.version
    landing = (
        "<!DOCTYPE html>\n"
        "<html lang=\"fr\"><head><meta charset=\"utf-8\"><title>Dolibarr</title></head>\n"
        f"<body><h1>{args.domain}</h1><p>Instance préparée, version {args.version}.</p></body></html>\n"
    )
    write_bytes(path / "public" / "index.html", landing, 0o644)
    save_manifest(path, manifest)
    emit("update", "ok", f"version {args.version}")


def command_modules(path: Path, args: argparse.Namespace) -> None:
    modules = parse_modules(args.modules or "")
    manifest = require_existing(path)
    if manifest.get("status") not in {"running", "stopped", "suspended"}:
        raise ScriptError("install_modules", "instance is not ready")
    if manifest.get("modules") == modules:
        emit("install_modules", "ok", "unchanged")
        return
    manifest["modules"] = modules
    write_json(path / "modules" / "enabled.json", {"modules": modules}, 0o644)
    save_manifest(path, manifest)
    emit("install_modules", "ok", f"enabled {len(modules)} modules")


def directory_size(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            total += item.stat().st_size
    return total


def command_backup(path: Path, args: argparse.Namespace) -> None:
    if not BACKUP_RE.match(args.backup_id or ""):
        raise ScriptError("backup", "invalid backup id")
    manifest = require_existing(path)
    if manifest.get("status") not in {"running", "stopped", "suspended"}:
        raise ScriptError("backup", "instance is not ready to back up")
    destination = path / "backups" / args.backup_id
    if destination.exists():
        if (destination / "META.json").exists():
            emit("backup", "ok", "unchanged")
            return
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    for child in path.iterdir():
        if child.name == "backups":
            continue
        target = destination / child.name
        if child.is_dir():
            shutil.copytree(child, target)
        else:
            shutil.copy2(child, target)
    for secret_name in ("secrets.env", "database.sql"):
        secret = destination / secret_name
        if secret.exists():
            os.chmod(secret, 0o600)
    key = destination / "ssl" / "private.key"
    if key.exists():
        os.chmod(key, 0o600)
    size = directory_size(destination)
    write_json(
        destination / "META.json",
        {"backup_id": args.backup_id, "domain": args.domain, "size_bytes": size},
        0o644,
    )
    emit("backup", "ok", f"stored {size} bytes")


def command_restore(path: Path, args: argparse.Namespace) -> None:
    if not BACKUP_RE.match(args.backup_id or ""):
        raise ScriptError("restore", "invalid backup id")
    manifest = require_existing(path)
    if manifest.get("status") != "stopped":
        raise ScriptError("restore", "instance must be stopped before restore")
    source = path / "backups" / args.backup_id
    if not (source / "META.json").exists():
        raise ScriptError("restore", "backup not found")
    for child in source.iterdir():
        if child.name == "META.json":
            continue
        target = path / child.name
        if child.is_dir():
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(child, target)
        else:
            shutil.copy2(child, target)
        if child.name in {"secrets.env", "database.sql"}:
            os.chmod(target, 0o600)
    key = path / "ssl" / "private.key"
    if key.exists():
        os.chmod(key, 0o600)
    restored = read_manifest(path) or manifest
    restored["status"] = "stopped"
    save_manifest(path, restored)
    emit("restore", "ok", "restored files and left the instance stopped")


def command_destroy(path: Path, _args: argparse.Namespace) -> None:
    if not path.exists():
        emit("destroy", "ok", "already absent")
        return
    manifest = read_manifest(path)
    partial = (path / ".partial").exists()
    status = manifest.get("status") if manifest else None
    if status == "running" and not partial:
        raise ScriptError("destroy", "refusing to destroy a running instance", code=3)
    shutil.rmtree(path)
    emit("destroy", "ok", "removed instance directory")


COMMANDS = {
    "provision": command_provision,
    "start": command_start,
    "stop": command_stop,
    "suspend": command_suspend,
    "update": command_update,
    "backup": command_backup,
    "restore": command_restore,
    "install-modules": command_modules,
    "destroy": command_destroy,
}


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Local Dolibarr instance agent")
    parser.add_argument("command", choices=sorted(COMMANDS))
    parser.add_argument("--domain", required=True)
    parser.add_argument("--data-root", required=True)
    parser.add_argument("--version", default="")
    parser.add_argument("--admin-user", default="")
    parser.add_argument("--modules", default="")
    parser.add_argument("--backup-id", default="")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    args = parse_args(sys.argv[1:] if argv is None else argv)
    domain = args.domain.strip().lower()
    if not DOMAIN_RE.match(domain):
        emit("validate", "error", "domain must be a DNS name")
        return 1
    args.domain = domain
    data_root = Path(args.data_root)
    try:
        path = instance_dir(data_root, domain)
        COMMANDS[args.command](path, args)
    except ScriptError as exc:
        emit(exc.step, "error", exc.detail)
        return exc.code
    except Exception as exc:
        emit("unexpected", "error", f"{exc.__class__.__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

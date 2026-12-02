"""The server-side agent script, without the control plane."""

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "deploy_instance.py"
PASSWORD = "correct-horse-battery"
DB_PASSWORD = "database-secret-value"


def run(args, data_root: Path, extra_env=None):
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ["HOME"],
        "DOLI_ENV": "test",
        "DOLI_INSTANCE_ADMIN_PASSWORD": PASSWORD,
        "DOLI_INSTANCE_DB_PASSWORD": DB_PASSWORD,
    }
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args, "--data-root", str(data_root)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def provision(tmp_path: Path, domain="acme.example.com"):
    return run(
        [
            "provision",
            "--domain",
            domain,
            "--version",
            "21.0.1",
            "--admin-user",
            "admin",
            "--modules",
            "modSociete,modFacture",
        ],
        tmp_path,
    )


def test_provision_is_idempotent_and_keeps_secrets_private(tmp_path):
    first = provision(tmp_path)
    assert first.returncode == 0, first.stdout + first.stderr
    assert PASSWORD not in first.stdout
    assert DB_PASSWORD not in first.stdout
    folder = tmp_path / "instances" / "acme.example.com"
    secrets = folder / "secrets.env"
    assert PASSWORD in secrets.read_text()
    assert secrets.stat().st_mode & 0o077 == 0
    assert (folder / "ssl" / "private.key").stat().st_mode & 0o077 == 0
    for path in folder.rglob("*"):
        if path.is_file() and path.stat().st_mode & stat.S_IROTH:
            text = path.read_text(errors="ignore")
            assert PASSWORD not in text
            assert DB_PASSWORD not in text
    second = provision(tmp_path)
    assert second.returncode == 0, second.stdout
    assert "unchanged" in second.stdout
    destroyed = run(["destroy", "--domain", "acme.example.com"], tmp_path)
    assert destroyed.returncode == 3
    assert folder.exists()


def test_failure_injection_can_be_destroyed(tmp_path):
    injected = run(
        ["provision", "--domain", "fresh.example.com", "--version", "21.0.1", "--admin-user", "admin"],
        tmp_path,
        {"DOLI_FAIL_STEP": "issue_certificate"},
    )
    assert injected.returncode == 1
    assert PASSWORD not in injected.stdout
    assert (tmp_path / "instances" / "fresh.example.com" / ".partial").exists()
    removed = run(["destroy", "--domain", "fresh.example.com"], tmp_path)
    assert removed.returncode == 0, removed.stdout
    assert not (tmp_path / "instances" / "fresh.example.com").exists()


def test_stop_backup_restore_and_update(tmp_path):
    assert provision(tmp_path).returncode == 0
    stopped = run(["stop", "--domain", "acme.example.com"], tmp_path)
    assert stopped.returncode == 0, stopped.stdout
    again = run(["stop", "--domain", "acme.example.com"], tmp_path)
    assert "unchanged" in again.stdout
    backup = run(["backup", "--domain", "acme.example.com", "--backup-id", "backup-0001"], tmp_path)
    assert backup.returncode == 0, backup.stdout
    repeated = run(["backup", "--domain", "acme.example.com", "--backup-id", "backup-0001"], tmp_path)
    assert "unchanged" in repeated.stdout
    manifest = json.loads((tmp_path / "instances" / "acme.example.com" / "manifest.json").read_text())
    manifest["version"] = "0.0.1"
    (tmp_path / "instances" / "acme.example.com" / "manifest.json").write_text(json.dumps(manifest))
    restored = run(["restore", "--domain", "acme.example.com", "--backup-id", "backup-0001"], tmp_path)
    assert restored.returncode == 0, restored.stdout
    manifest = json.loads((tmp_path / "instances" / "acme.example.com" / "manifest.json").read_text())
    assert manifest["version"] == "21.0.1"
    assert manifest["status"] == "stopped"
    updated = run(["update", "--domain", "acme.example.com", "--version", "21.0.2"], tmp_path)
    assert updated.returncode == 0, updated.stdout
    manifest = json.loads((tmp_path / "instances" / "acme.example.com" / "manifest.json").read_text())
    assert manifest["version"] == "21.0.2"


def test_rejects_a_bad_domain(tmp_path):
    result = run(["provision", "--domain", "not a domain", "--version", "21.0.1", "--admin-user", "admin"], tmp_path)
    assert result.returncode == 1
    assert "domain" in result.stdout

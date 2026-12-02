"""Redaction, encryption, the SSH argv shape, and production startup checks."""

import os
import subprocess
import sys
from pathlib import Path

from cryptography.fernet import Fernet

from app.provisioning import build_ssh_command
from app.security import decrypt, encrypt, redact

ROOT = Path(__file__).resolve().parents[1]


def test_redact_removes_labeled_secrets_and_exact_values():
    message = redact("password=correct-horse-battery token: abc", ["correct-horse-battery"])
    assert "correct-horse-battery" not in message
    assert "[REDACTED]" in message


def test_encrypt_round_trip_does_not_store_plaintext():
    token = encrypt("correct-horse-battery")
    assert token.startswith("gAAAA")
    assert "correct-horse-battery" not in token
    assert decrypt(token) == "correct-horse-battery"


def test_ssh_command_is_not_a_shell_string():
    command = build_ssh_command(
        user="deploy",
        host="10.0.0.8",
        port=2222,
        key_path="/tmp/instance.key",
        remote_argv=["python3", "deploy_instance.py", "provision", "--domain", "acme.example.com"],
    )
    assert command[0] == "ssh"
    assert "BatchMode=yes" in command
    assert "IdentitiesOnly=yes" in command
    assert command[command.index("--") + 1] == "python3"
    assert "deploy@10.0.0.8" in command
    assert isinstance(command, list)


def _settings_env(doli_env: str) -> dict[str, str]:
    return {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", "/tmp"),
        "DOLI_ENV": doli_env,
        "DOLI_ADMIN_TOKEN": "dev-admin-token",
        "DOLI_OPERATOR_TOKEN": "dev-operator-token",
        "DOLI_SECRET_KEY": Fernet.generate_key().decode(),
        "DATABASE_URL": "postgresql+psycopg://ubuntu@/dolibarr_saas?host=/var/run/postgresql",
    }


def _load_settings(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", "from app.config import Settings; Settings()"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_published_tokens_are_refused_in_every_environment():
    for name in ("production", "Production", "prod", "development"):
        completed = _load_settings(_settings_env(name))
        assert completed.returncode != 0, name
        assert "Refusing to start with development credentials" in completed.stderr

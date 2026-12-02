#!/usr/bin/env python3
"""Write a gitignored .env with fresh local credentials. Leave an existing file untouched."""

import secrets
from pathlib import Path

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / ".env"
PLACEHOLDERS = (
    "DOLI_SECRET_KEY=REPLACE_ME",
    "DOLI_ADMIN_TOKEN=REPLACE_ME",
    "DOLI_OPERATOR_TOKEN=REPLACE_ME",
)


def main() -> int:
    if TARGET.exists():
        return 0
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    missing = [item for item in PLACEHOLDERS if item not in example]
    if missing:
        raise SystemExit("credential placeholders are missing from .env.example")
    text = example
    text = text.replace("DOLI_SECRET_KEY=REPLACE_ME", f"DOLI_SECRET_KEY={Fernet.generate_key().decode()}", 1)
    text = text.replace("DOLI_ADMIN_TOKEN=REPLACE_ME", f"DOLI_ADMIN_TOKEN={secrets.token_urlsafe(24)}", 1)
    text = text.replace("DOLI_OPERATOR_TOKEN=REPLACE_ME", f"DOLI_OPERATOR_TOKEN={secrets.token_urlsafe(24)}", 1)
    TARGET.write_text(text, encoding="utf-8")
    TARGET.chmod(0o600)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

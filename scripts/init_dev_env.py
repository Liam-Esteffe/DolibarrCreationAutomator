#!/usr/bin/env python3
"""Write a gitignored .env with a fresh Fernet key. Leave an existing file untouched."""

from pathlib import Path

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / ".env"
PLACEHOLDER = "DOLI_SECRET_KEY=REPLACE_ME"


def main() -> int:
    if TARGET.exists():
        return 0
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    if PLACEHOLDER not in example:
        raise SystemExit("DOLI_SECRET_KEY placeholder is missing from .env.example")
    key = Fernet.generate_key().decode()
    TARGET.write_text(example.replace(PLACEHOLDER, f"DOLI_SECRET_KEY={key}", 1), encoding="utf-8")
    TARGET.chmod(0o600)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

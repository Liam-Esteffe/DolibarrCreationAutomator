"""Test process settings. Imported before the application so the test database is selected."""

import os
import shutil
from pathlib import Path

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "var" / "test-data"

os.environ["DOLI_ENV"] = "test"
os.environ["DOLI_EMBED_WORKER"] = "0"
os.environ["DOLI_ADMIN_TOKEN"] = "test-admin"
os.environ["DOLI_OPERATOR_TOKEN"] = "test-operator"
os.environ["DOLI_SECRET_KEY"] = Fernet.generate_key().decode()
os.environ["DATABASE_URL"] = "postgresql+psycopg://ubuntu@/dolibarr_saas_test?host=/var/run/postgresql"
os.environ["DOLI_DATA_DIR"] = str(DATA)
os.environ.pop("DOLI_FAIL_STEP", None)

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import engine
from app.main import app


@pytest.fixture
def client():
    if DATA.exists():
        shutil.rmtree(DATA)
    DATA.mkdir(parents=True)
    with TestClient(app) as test_client:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "TRUNCATE servers, instances, tasks, events, event_logs, backups "
                    "RESTART IDENTITY CASCADE"
                )
            )
        yield test_client

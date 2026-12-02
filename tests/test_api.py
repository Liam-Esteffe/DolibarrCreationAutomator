"""Control-plane flow: provision, operate, back up, fail, and retry."""

import json
from pathlib import Path

from sqlalchemy import select

from app.db import SessionLocal
from app.models import EventLog, Instance, Server, Task
from app.worker import process_one
from tests.conftest import DATA

PASSWORD = "correct-horse-battery"
PEM = "-----BEGIN OPENSSH PRIVATE KEY-----\nTESTKEYMATERIAL\n-----END OPENSSH PRIVATE KEY-----\n"


def auth(role="admin", key=None, actor="ada"):
    token = "test-admin" if role == "admin" else "test-operator"
    headers = {"Authorization": f"Bearer {token}", "X-Actor": actor}
    if key:
        headers["Idempotency-Key"] = key
    return headers


def drain(limit=8):
    count = 0
    while process_one():
        count += 1
        assert count <= limit
    return count


def create_server(client, **overrides):
    body = {
        "name": "edge-1",
        "hostname": "localhost",
        "ssh_user": "deploy",
        "ssh_port": 22,
        "driver": "local",
    }
    body.update(overrides)
    return client.post("/api/servers", json=body, headers=auth())


def create_instance(client, server_id, key, **overrides):
    body = {
        "server_id": server_id,
        "client_name": "Acme",
        "domain": "acme.example.com",
        "dolibarr_version": "21.0.1",
        "admin_username": "admin",
        "admin_password": PASSWORD,
        "modules": ["modSociete", "modFacture"],
    }
    body.update(overrides)
    return client.post("/api/instances", json=body, headers=auth(key=key))


def test_health_and_auth(client):
    health = client.get("/api/health")
    assert health.status_code == 200, health.text
    assert health.json()["status"] == "ok"

    missing = client.get("/api/me")
    assert missing.status_code == 401
    invalid = client.get("/api/me", headers={"Authorization": "Bearer nope"})
    assert invalid.status_code == 401

    me = client.get("/api/me", headers=auth(actor="ada"))
    assert me.status_code == 200, me.text
    assert me.json() == {"role": "admin", "actor": "ada"}

    operator = client.get("/api/me", headers=auth(role="operator", actor="ops"))
    assert operator.json()["role"] == "operator"


def test_operator_cannot_register_or_delete_servers(client):
    created = create_server(client)
    assert created.status_code == 201, created.text
    denied = client.post(
        "/api/servers",
        json={"name": "edge-2", "hostname": "localhost", "ssh_user": "deploy", "driver": "local"},
        headers=auth(role="operator"),
    )
    assert denied.status_code == 403, denied.text
    removed = client.delete(f"/api/servers/{created.json()['id']}", headers=auth(role="operator"))
    assert removed.status_code == 403, removed.text


def test_provision_operate_backup_and_hide_secrets(client):
    created = create_server(client, ssh_private_key=PEM)
    assert created.status_code == 201, created.text
    assert "TESTKEYMATERIAL" not in created.text
    server_id = created.json()["id"]

    again = create_server(client, ssh_private_key=PEM)
    assert again.status_code == 200, again.text
    assert again.json()["id"] == server_id

    conflict = create_server(client, hostname="10.0.0.8")
    assert conflict.status_code == 409, conflict.text

    heartbeat = client.post(
        f"/api/servers/{server_id}/heartbeat",
        json={"cpu_load": 0.4, "disk_free_mb": 20000, "status": "online"},
        headers=auth(role="operator"),
    )
    assert heartbeat.status_code == 200, heartbeat.text
    assert heartbeat.json()["cpu_load"] == 0.4

    probed = client.post(f"/api/servers/{server_id}/probe", headers=auth(role="operator"))
    assert probed.status_code == 200, probed.text
    assert probed.json()["disk_free_mb"] >= 0
    assert probed.json()["status"] in ("online", "degraded")
    assert probed.json()["instance_count"] == 0

    accepted = create_instance(client, server_id, "provision-acme-001")
    assert accepted.status_code == 202, accepted.text
    assert PASSWORD not in accepted.text
    instance_id = accepted.json()["instance"]["id"]
    task_id = accepted.json()["task"]["id"]
    assert accepted.json()["instance"]["status"] == "provisioning"

    replay = create_instance(client, server_id, "provision-acme-001", domain="other.example.com")
    assert replay.status_code == 200, replay.text
    assert replay.json()["task"]["id"] == task_id
    assert replay.json()["instance"]["domain"] == "acme.example.com"

    busy = client.post(f"/api/instances/{instance_id}/stop", headers=auth(key="stop-too-soon"))
    assert busy.status_code == 409, busy.text

    assert drain() == 1
    done = client.get(f"/api/tasks/{task_id}", headers=auth())
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "succeeded"
    assert done.json()["progress"] == 100

    duplicate = create_instance(client, server_id, "provision-acme-002")
    assert duplicate.status_code == 409, duplicate.text

    instance = client.get(f"/api/instances/{instance_id}", headers=auth())
    assert instance.json()["status"] == "running"
    assert instance.json()["modules"] == ["modSociete", "modFacture"]
    assert PASSWORD not in instance.text

    folder = DATA / "instances" / "acme.example.com"
    assert (folder / "manifest.json").exists()
    assert (folder / "public" / "index.html").read_text().count("21.0.1") == 1
    secrets = folder / "secrets.env"
    assert PASSWORD in secrets.read_text()
    assert secrets.stat().st_mode & 0o077 == 0
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["status"] == "running"

    updated = client.post(
        f"/api/instances/{instance_id}/update",
        json={"dolibarr_version": "21.0.2"},
        headers=auth(key="update-acme-001", role="operator"),
    )
    assert updated.status_code == 202, updated.text
    assert drain() == 1
    assert client.get(f"/api/instances/{instance_id}", headers=auth()).json()["dolibarr_version"] == "21.0.2"

    stopped = client.post(f"/api/instances/{instance_id}/stop", headers=auth(key="stop-acme-001"))
    assert stopped.status_code == 202, stopped.text
    same_stop = client.post(f"/api/instances/{instance_id}/stop", headers=auth(key="stop-acme-001"))
    assert same_stop.status_code == 200, same_stop.text
    assert same_stop.json()["task"]["id"] == stopped.json()["task"]["id"]
    assert drain() == 1
    assert client.get(f"/api/instances/{instance_id}", headers=auth()).json()["status"] == "stopped"

    backed_up = client.post(f"/api/instances/{instance_id}/backups", headers=auth(key="backup-acme-001"))
    assert backed_up.status_code == 202, backed_up.text
    assert drain() == 1
    overview = client.get("/api/overview", headers=auth())
    assert overview.status_code == 200, overview.text
    assert PASSWORD not in overview.text
    backups = [item for item in overview.json()["backups"] if item["instance_id"] == instance_id]
    assert len(backups) == 1
    assert backups[0]["status"] == "succeeded"
    assert backups[0]["size_bytes"] > 0
    backup_id = backups[0]["id"]

    restored = client.post(
        f"/api/instances/{instance_id}/backups/{backup_id}/restore",
        headers=auth(key="restore-acme-001"),
    )
    assert restored.status_code == 202, restored.text
    assert drain() == 1
    assert client.get(f"/api/instances/{instance_id}", headers=auth()).json()["status"] == "stopped"

    started = client.post(f"/api/instances/{instance_id}/start", headers=auth(key="start-acme-001"))
    assert started.status_code == 202, started.text
    assert drain() == 1
    suspended = client.post(f"/api/instances/{instance_id}/suspend", headers=auth(key="suspend-acme-001"))
    assert suspended.status_code == 202, suspended.text
    assert drain() == 1
    current = client.get(f"/api/instances/{instance_id}", headers=auth()).json()
    assert current["status"] == "suspended"

    illegal = client.post(f"/api/instances/{instance_id}/stop", headers=auth(key="stop-while-suspended"))
    assert illegal.status_code == 202, illegal.text
    assert drain() == 1

    timeline = client.get("/api/overview", headers=auth()).json()["events"]
    assert timeline[0]["actor"] == "ada"
    assert {item["status"] for item in timeline} <= {"succeeded", "running", "failed"}
    assert any(item["action"] == "provision" and item["status"] == "succeeded" for item in timeline)

    with SessionLocal() as session:
        stored = session.get(Server, server_id)
        assert stored.ssh_private_key_encrypted.startswith("gAAAA")
        assert "TESTKEYMATERIAL" not in stored.ssh_private_key_encrypted
        row = session.get(Instance, instance_id)
        assert PASSWORD not in row.admin_password_encrypted
        tasks = session.scalars(select(Task)).all()
        logs = session.scalars(select(EventLog)).all()
        blob = json.dumps([task.payload for task in tasks]) + "\n" + "\n".join(log.message for log in logs)
        for task in tasks:
            blob += "\n" + (task.error or "")
        assert PASSWORD not in blob


def test_failed_provision_rolls_back_and_can_retry(client, monkeypatch):
    server_id = create_server(client).json()["id"]
    monkeypatch.setenv("DOLI_FAIL_STEP", "issue_certificate")
    accepted = create_instance(client, server_id, "provision-fail-001", domain="broken.example.com")
    assert accepted.status_code == 202, accepted.text
    instance_id = accepted.json()["instance"]["id"]
    assert drain() == 1
    failed = client.get(f"/api/instances/{instance_id}", headers=auth())
    assert failed.json()["status"] == "error"
    assert PASSWORD not in failed.text
    folder = DATA / "instances" / "broken.example.com"
    assert not folder.exists()
    overview = client.get("/api/overview", headers=auth()).text
    assert PASSWORD not in overview

    monkeypatch.delenv("DOLI_FAIL_STEP", raising=False)
    retried = client.post(f"/api/instances/{instance_id}/retry", headers=auth(key="provision-retry-001"))
    assert retried.status_code == 202, retried.text
    assert drain() == 1
    assert client.get(f"/api/instances/{instance_id}", headers=auth()).json()["status"] == "running"
    assert (DATA / "instances" / "broken.example.com" / "manifest.json").exists()


def test_ssh_driver_is_not_executed(client):
    created = create_server(client, name="remote-1", hostname="10.0.0.9", driver="ssh")
    assert created.status_code == 201, created.text
    refused = create_instance(client, created.json()["id"], "ssh-provision-001", domain="ssh.example.com")
    assert refused.status_code == 400, refused.text
    probe = client.post(f"/api/servers/{created.json()['id']}/probe", headers=auth())
    assert probe.status_code == 501, probe.text


def test_delete_server_blocked_while_instances_exist(client):
    server_id = create_server(client).json()["id"]
    assert create_instance(client, server_id, "keep-001").status_code == 202
    blocked = client.delete(f"/api/servers/{server_id}", headers=auth())
    assert blocked.status_code == 409, blocked.text
    assert drain() == 1
    still_blocked = client.delete(f"/api/servers/{server_id}", headers=auth())
    assert still_blocked.status_code == 409, still_blocked.text

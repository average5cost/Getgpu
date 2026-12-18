"""API integration tests for FastAPI dashboard and secret preservation."""

from __future__ import annotations

from pathlib import Path
from fastapi.testclient import TestClient

from getgpu.config import EnvSettings
from getgpu.web.app import create_app


def test_dashboard_and_task_lifecycle(tmp_path: Path) -> None:
    env = EnvSettings(adapter="mock", db_path=str(tmp_path / "api.db"))
    app = create_app(env=env, autostart=False)
    client = TestClient(app)

    assert client.get("/").status_code == 200
    assert client.get("/api/overview").status_code == 200

    # Save settings with secret, then update without secret -> must preserve secret
    res = client.put(
        "/api/settings",
        json={
            "adapter": "mock",
            "autodl_token": "secret-token-123",
            "poll_interval_sec": 20,
            "poll_jitter_sec": 3,
            "smtp": {"enabled": False, "password": "smtp-secret"},
        },
    )
    assert res.status_code == 200
    assert res.json()["has_autodl_token"] is True
    assert res.json()["autodl_token"] == ""

    res2 = client.put(
        "/api/settings",
        json={"adapter": "mock", "autodl_token": "", "poll_interval_sec": 30},
    )
    assert res2.status_code == 200
    assert res2.json()["has_autodl_token"] is True
    assert app.state.engine.settings.autodl_token == "secret-token-123"

    # Create dry-run task with quota 1 -> poll once -> auto locks to MONITOR_ONLY
    created = client.post(
        "/api/tasks",
        json={
            "name": "API演习测试",
            "gpu_patterns": ["40系", "3090"],
            "quota_cards": 1,
            "acquire_mode": "power_on_first",
            "dry_run": True,
        },
    ).json()
    assert created["state"] == "ARMED"

    client.post("/api/poll")
    overview = client.get("/api/overview").json()
    task = overview["tasks"][0]
    assert task["acquired_cards"] == 1
    assert task["state"] == "MONITOR_ONLY"

    # Manual rearm resets quota and returns to ARMED
    rearmed = client.post(
        f"/api/tasks/{task['id']}/rearm",
        json={"reset_acquired": True},
    ).json()
    assert rearmed["acquired_cards"] == 0
    assert rearmed["state"] == "ARMED"


def test_userscript_and_token_sync(tmp_path: Path) -> None:
    env = EnvSettings(adapter="mock", db_path=str(tmp_path / "sync.db"))
    app = create_app(env=env, autostart=False)
    client = TestClient(app)

    sync_key = client.get("/api/settings").json()["sync_key"]
    assert len(sync_key) >= 16

    js_res = client.get("/api/userscript/getgpu-sync.user.js")
    assert js_res.status_code == 200
    assert "==UserScript==" in js_res.text
    assert sync_key in js_res.text

    # Wrong key must be rejected with 403
    bad = client.post(
        "/api/token/sync",
        headers={"X-Sync-Key": "wrong-key"},
        json={"token": "x" * 40, "switch_to_web": True},
    )
    assert bad.status_code == 403

    # Valid key updates token and switches adapter to autodl_web
    good_token = "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjE5OTk5OTk5OTl9.sig"
    ok1 = client.post(
        "/api/token/sync",
        headers={"X-Sync-Key": sync_key},
        json={"token": good_token, "switch_to_web": True},
    )
    assert ok1.status_code == 200
    assert ok1.json()["updated"] is True
    assert app.state.engine.settings.autodl_token == good_token
    assert app.state.engine.settings.adapter == "autodl_web"

    # Re-sending identical token is idempotent (updated=False)
    ok2 = client.post(
        "/api/token/sync",
        headers={"X-Sync-Key": sync_key},
        json={"token": good_token, "switch_to_web": True},
    )
    assert ok2.status_code == 200
    assert ok2.json()["updated"] is False

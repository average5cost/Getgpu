"""FastAPI backend exposing dashboard UI, task management, and settings API."""

from __future__ import annotations

import hmac
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from getgpu.config import EnvSettings, RuntimeSettings
from getgpu.engine.scheduler import MonitorEngine
from getgpu.models import EventRecord, MonitorTaskCreate, TaskState
from getgpu.notifiers.manager import NotificationManager
from getgpu.storage import Storage
from getgpu.token_utils import inspect_jwt_token
from getgpu.web.userscript import render_userscript

STATIC_DIR = Path(__file__).parent / "static"


class RearmPayload(BaseModel):
    reset_acquired: bool = True


class TokenSyncPayload(BaseModel):
    token: str
    switch_to_web: bool = False


def _mask_settings(settings: RuntimeSettings) -> dict[str, Any]:
    data = settings.model_dump()
    data["has_autodl_token"] = bool(settings.autodl_token)
    data["autodl_token"] = ""
    data["smtp"]["has_password"] = bool(settings.smtp.password)
    data["smtp"]["password"] = ""
    data["telegram"]["has_bot_token"] = bool(settings.telegram.bot_token)
    data["telegram"]["bot_token"] = ""
    return data


def _merge_secrets(old: RuntimeSettings, incoming: RuntimeSettings) -> RuntimeSettings:
    merged = incoming.model_copy(deep=True)
    if not merged.autodl_token:
        merged.autodl_token = old.autodl_token
    if not merged.smtp.password:
        merged.smtp.password = old.smtp.password
    if not merged.telegram.bot_token:
        merged.telegram.bot_token = old.telegram.bot_token
    merged.sync_key = old.sync_key
    return merged


def create_app(
    env: EnvSettings | None = None,
    engine: MonitorEngine | None = None,
    autostart: bool = True,
) -> FastAPI:
    env_cfg = env or EnvSettings()
    storage = engine.storage if engine else Storage(env_cfg.resolved_db_path())
    runtime_cfg = engine.settings if engine else storage.load_settings(env_cfg.to_runtime())
    notifier = engine.notifier if engine else NotificationManager(runtime_cfg)
    monitor = engine or MonitorEngine(storage=storage, settings=runtime_cfg, notifier=notifier)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if autostart:
            await monitor.start()
        yield
        if autostart:
            await monitor.stop()

    app = FastAPI(title="GetGPU", version="0.1.0", lifespan=lifespan)
    app.state.engine = monitor
    app.state.storage = storage
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/overview")
    async def overview() -> dict[str, Any]:
        return {
            "adapter": monitor.adapter.name,
            "paused": monitor.paused,
            "poll_mode": monitor.poll_mode,
            "armed_poll_interval_sec": monitor.settings.armed_poll_interval_sec,
            "poll_interval_sec": monitor.settings.poll_interval_sec,
            "direct_connect": monitor.settings.direct_connect,
            "last_poll_at": monitor.last_poll_at,
            "last_error": monitor.last_error,
            "token_info": inspect_jwt_token(monitor.settings.autodl_token),
            "machines": [m.model_dump() for m in monitor.latest_machines],
            "instances": [i.model_dump() for i in monitor.latest_instances],
            "tasks": [t.model_dump() for t in storage.list_tasks()],
            "events": [e.model_dump() for e in storage.list_events(limit=60)],
        }

    @app.post("/api/poll")
    async def trigger_poll() -> dict[str, int]:
        return await monitor.run_once(force_refresh_instances=True)

    @app.post("/api/pause")
    async def toggle_global_pause(paused: bool = True) -> dict[str, bool]:
        monitor.paused = paused
        return {"paused": monitor.paused}

    _register_task_and_settings_routes(app, monitor, storage)
    return app


def _register_task_and_settings_routes(
    app: FastAPI,
    monitor: MonitorEngine,
    storage: Storage,
) -> None:
    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return _mask_settings(monitor.settings)

    @app.put("/api/settings")
    async def update_settings(payload: RuntimeSettings) -> dict[str, Any]:
        merged = _merge_secrets(monitor.settings, payload)
        storage.save_settings(merged)
        await monitor.reload_settings(merged)
        return _mask_settings(merged)

    @app.post("/api/settings/test-auth")
    async def test_auth() -> dict[str, Any]:
        ok, msg = await monitor.adapter.check_auth()
        return {"ok": ok, "message": msg}

    @app.post("/api/settings/test-email")
    async def test_email() -> dict[str, Any]:
        ok, msg = await monitor.notifier.send_test_email()
        return {"ok": ok, "message": msg}

    @app.post("/api/token/sync")
    async def sync_token(
        payload: TokenSyncPayload,
        x_sync_key: str = Header(default="", alias="X-Sync-Key"),
    ) -> dict[str, Any]:
        expected = monitor.settings.sync_key
        if not expected or not hmac.compare_digest(x_sync_key.strip(), expected):
            raise HTTPException(status_code=403, detail="同步密钥 (X-Sync-Key) 不匹配")
        new_token = payload.token.strip()
        if len(new_token) < 20:
            raise HTTPException(status_code=400, detail="Token 格式无效")

        token_info = inspect_jwt_token(new_token)
        same_token = new_token == monitor.settings.autodl_token
        need_switch = payload.switch_to_web and monitor.settings.adapter != "autodl_web"
        if same_token and not need_switch:
            return {"ok": True, "updated": False, "message": "Token 已是最新", "token_info": token_info}

        updated = monitor.settings.model_copy(deep=True)
        updated.autodl_token = new_token
        if payload.switch_to_web:
            updated.adapter = "autodl_web"
        storage.save_settings(updated)
        await monitor.reload_settings(updated)
        storage.add_event(
            EventRecord(
                level="success",
                event_type="token_sync",
                title="已通过油猴脚本自动同步最新 AutoDL Token",
                detail=f"状态：{token_info.get('label', '')}",
            )
        )
        return {"ok": True, "updated": True, "message": "Token 已更新并生效", "token_info": token_info}

    @app.get("/api/userscript/getgpu-sync.user.js")
    async def download_userscript(request: Request) -> PlainTextResponse:
        server_url = str(request.base_url).rstrip("/")
        script = render_userscript(server_url=server_url, sync_key=monitor.settings.sync_key)
        return PlainTextResponse(
            content=script,
            media_type="application/javascript; charset=utf-8",
            headers={"Content-Disposition": 'inline; filename="getgpu-sync.user.js"'},
        )

    @app.post("/api/tasks")
    async def create_task(payload: MonitorTaskCreate) -> dict[str, Any]:
        task = storage.create_task(payload)
        return task.model_dump()

    @app.put("/api/tasks/{task_id}")
    async def update_task(task_id: str, payload: MonitorTaskCreate) -> dict[str, Any]:
        task = storage.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        for key, value in payload.model_dump().items():
            setattr(task, key, value)
        if task.quota_cards == 0:
            task.state = TaskState.MONITOR_ONLY
        storage.save_task(task)
        return task.model_dump()

    @app.delete("/api/tasks/{task_id}")
    async def delete_task(task_id: str) -> dict[str, bool]:
        if not storage.delete_task(task_id):
            raise HTTPException(status_code=404, detail="任务不存在")
        return {"deleted": True}

    @app.post("/api/tasks/{task_id}/rearm")
    async def rearm_task(task_id: str, body: RearmPayload) -> dict[str, Any]:
        task = monitor.rearm_task(task_id, reset_acquired=body.reset_acquired)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        return task.model_dump()

    @app.post("/api/tasks/{task_id}/monitor-only")
    async def set_monitor_only(task_id: str) -> dict[str, Any]:
        task = storage.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        task.state = TaskState.MONITOR_ONLY
        storage.save_task(task)
        return task.model_dump()

    @app.post("/api/tasks/{task_id}/toggle-pause")
    async def toggle_task_pause(task_id: str) -> dict[str, Any]:
        task = storage.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="任务不存在")
        if task.state == TaskState.PAUSED:
            task.state = (
                TaskState.MONITOR_ONLY
                if task.acquired_cards >= task.quota_cards
                else TaskState.ARMED
            )
        else:
            task.state = TaskState.PAUSED
        storage.save_task(task)
        return task.model_dump()

"""Command-line interface supporting Web server, Windows tray, and headless worker modes."""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
import uvicorn

from getgpu.config import EnvSettings
from getgpu.engine.scheduler import MonitorEngine
from getgpu.notifiers.manager import NotificationManager
from getgpu.storage import Storage
from getgpu.web.app import create_app


async def _run_headless_worker(env: EnvSettings) -> None:
    storage = Storage(env.resolved_db_path())
    runtime = storage.load_settings(env.to_runtime())
    notifier = NotificationManager(runtime)
    engine = MonitorEngine(storage=storage, settings=runtime, notifier=notifier)
    await engine.start()
    print(f"[GetGPU] 无界面后台模式已启动 (adapter={engine.adapter.name}, db={env.db_path})")

    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    try:
        while not stop.is_set():
            await asyncio.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        await engine.stop()


async def _run_single_check(env: EnvSettings) -> None:
    storage = Storage(env.resolved_db_path())
    runtime = storage.load_settings(env.to_runtime())
    notifier = NotificationManager(runtime)
    engine = MonitorEngine(storage=storage, settings=runtime, notifier=notifier)
    try:
        stats = await engine.run_once()
        print(f"检测完成: 市场机器={stats['machines']}, 我的实例={stats['instances']}, 任务={stats['tasks']}")
        if engine.last_error:
            print(f"错误: {engine.last_error}")
    finally:
        await engine.adapter.close()


async def _run_test_email(env: EnvSettings) -> None:
    storage = Storage(env.resolved_db_path())
    runtime = storage.load_settings(env.to_runtime())
    notifier = NotificationManager(runtime)
    ok, msg = await notifier.send_test_email()
    print(("[OK] " if ok else "[FAIL] ") + msg)
    sys.exit(0 if ok else 1)


def main() -> None:
    parser = argparse.ArgumentParser(prog="getgpu", description="AutoDL GPU 监测与配额自动拿卡助手")
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="启动本地/服务器 Web 看板与监控引擎")
    p_serve.add_argument("--host", default=None)
    p_serve.add_argument("--port", type=int, default=None)

    p_tray = sub.add_parser("tray", help="启动 Windows 系统托盘 + 本地 Web 看板")
    p_tray.add_argument("--host", default=None)
    p_tray.add_argument("--port", type=int, default=None)

    sub.add_parser("worker", help="纯无界面命令行后台轮询（适合云服务器 24 小时挂机）")
    sub.add_parser("check", help="执行一次检测并打印摘要")
    sub.add_parser("test-email", help="发送一封测试邮件验证手机邮箱通知")

    args = parser.parse_args()
    env = EnvSettings()
    cmd = args.command or "serve"

    if cmd == "serve":
        app = create_app(env=env, autostart=True)
        uvicorn.run(app, host=args.host or env.host, port=args.port or env.port)
    elif cmd == "tray":
        from getgpu.tray import run_tray
        run_tray(host=args.host, port=args.port)
    elif cmd == "worker":
        asyncio.run(_run_headless_worker(env))
    elif cmd == "check":
        asyncio.run(_run_single_check(env))
    elif cmd == "test-email":
        asyncio.run(_run_test_email(env))

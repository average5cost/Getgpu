"""Windows system tray wrapper running the local FastAPI dashboard in background."""

from __future__ import annotations

import threading
import webbrowser
import uvicorn

from getgpu.config import EnvSettings
from getgpu.web.app import create_app


def _make_tray_icon():
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (64, 64), color=(15, 23, 42))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((6, 6, 58, 58), radius=12, fill=(37, 99, 235))
    draw.text((16, 20), "GPU", fill=(255, 255, 255))
    return img


def run_tray(host: str | None = None, port: int | None = None) -> None:
    try:
        import pystray
    except ImportError as exc:
        raise RuntimeError(
            "未安装托盘依赖，请运行: pip install pystray pillow"
        ) from exc

    env = EnvSettings()
    bind_host = host or env.host
    bind_port = port or env.port
    url = f"http://{bind_host}:{bind_port}"

    app = create_app(env=env, autostart=True)
    server_cfg = uvicorn.Config(app, host=bind_host, port=bind_port, log_level="warning")
    server = uvicorn.Server(server_cfg)

    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    icon_holder: dict[str, object] = {}

    def desktop_notify(title: str, body: str) -> None:
        tray_icon = icon_holder.get("icon")
        if tray_icon is not None:
            try:
                tray_icon.notify(body[:200], title[:64])  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                pass

    app.state.engine.notifier.register_desktop_hook(desktop_notify)

    def on_open(_icon, _item) -> None:
        webbrowser.open(url)

    def on_toggle_pause(_icon, _item) -> None:
        engine = app.state.engine
        engine.paused = not engine.paused

    def on_quit(icon, _item) -> None:
        server.should_exit = True
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(f"打开 GetGPU 看板 ({bind_port})", on_open, default=True),
        pystray.MenuItem(
            lambda _item: "恢复轮询" if app.state.engine.paused else "暂停轮询",
            on_toggle_pause,
        ),
        pystray.MenuItem("退出 GetGPU", on_quit),
    )

    icon = pystray.Icon("GetGPU", _make_tray_icon(), "GetGPU · AutoDL 显卡助手", menu)
    icon_holder["icon"] = icon
    webbrowser.open(url)
    icon.run()

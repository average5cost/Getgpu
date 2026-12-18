"""Unified notification dispatcher for SMTP email, Telegram, and local desktop alerts."""

from __future__ import annotations

from collections.abc import Callable
from getgpu.config import RuntimeSettings
from getgpu.notifiers.email_smtp import send_email
from getgpu.notifiers.telegram import send_telegram


DesktopHook = Callable[[str, str], None]


class NotificationManager:
    def __init__(self, settings: RuntimeSettings) -> None:
        self.settings = settings
        self._desktop_hooks: list[DesktopHook] = []

    def update_settings(self, settings: RuntimeSettings) -> None:
        self.settings = settings

    def register_desktop_hook(self, hook: DesktopHook) -> None:
        self._desktop_hooks.append(hook)

    async def notify(
        self,
        title: str,
        body: str,
        badge: str = "GetGPU",
    ) -> list[tuple[str, bool, str]]:
        results: list[tuple[str, bool, str]] = []

        for hook in self._desktop_hooks:
            try:
                hook(title, body)
                results.append(("desktop", True, "桌面提示已触发"))
            except Exception as exc:  # noqa: BLE001
                results.append(("desktop", False, f"桌面提示失败: {exc}"))

        if self.settings.smtp.enabled:
            ok, msg = await send_email(self.settings.smtp, title, body, badge=badge)
            results.append(("email", ok, msg))

        if self.settings.telegram.enabled:
            ok, msg = await send_telegram(self.settings.telegram, f"{title}\n\n{body}")
            results.append(("telegram", ok, msg))

        return results

    async def send_test_email(self) -> tuple[bool, str]:
        return await send_email(
            self.settings.smtp,
            subject="[GetGPU 测试] 邮件提醒通路正常",
            body=(
                "这是一封来自 GetGPU 的测试邮件。\n"
                "当系统自动帮你拿下显卡、切换为仅监测模式或检测到目标空卡时，你会在这里收到通知。"
            ),
            badge="连接测试",
        )

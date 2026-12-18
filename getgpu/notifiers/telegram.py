"""Optional Telegram Bot push notifier."""

from __future__ import annotations

import httpx
from getgpu.config import TelegramConfig


async def send_telegram(cfg: TelegramConfig, text: str) -> tuple[bool, str]:
    if not cfg.bot_token or not cfg.chat_id:
        return False, "Telegram 配置不完整"
    url = f"https://api.telegram.org/bot{cfg.bot_token}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                url,
                json={"chat_id": cfg.chat_id, "text": text},
            )
            if resp.status_code >= 400:
                return False, f"Telegram 返回 HTTP {resp.status_code}: {resp.text[:120]}"
        return True, "Telegram 推送成功"
    except Exception as exc:  # noqa: BLE001
        return False, f"Telegram 推送失败: {exc}"

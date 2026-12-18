"""Local JWT token expiry inspection (no network call, no signature verification)."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from typing import Any


EXPIRING_SOON_SEC = 24 * 3600


def _decode_b64url(segment: str) -> bytes:
    padding = "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(segment + padding)


def _format_remaining(seconds: int) -> str:
    if seconds <= 0:
        return "已过期"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days > 0:
        return f"{days}天 {hours}小时"
    if hours > 0:
        return f"{hours}小时 {minutes}分"
    return f"{max(1, minutes)}分钟"


def inspect_jwt_token(
    token: str,
    now_ts: float | None = None,
    warn_before_sec: int = EXPIRING_SOON_SEC,
) -> dict[str, Any]:
    raw = (token or "").strip()
    if not raw:
        return {"status": "empty", "label": "未配置 Token", "exp": None, "remaining_sec": None}
    if raw.lower().startswith("bearer "):
        raw = raw[7:].strip()

    parts = raw.split(".")
    if len(parts) != 3:
        return {"status": "unknown", "label": "非 JWT 格式（无法解析有效期）", "exp": None, "remaining_sec": None}

    try:
        payload = json.loads(_decode_b64url(parts[1]).decode("utf-8"))
    except Exception:  # noqa: BLE001
        return {"status": "unknown", "label": "Token 解析失败", "exp": None, "remaining_sec": None}

    exp = payload.get("exp")
    if not isinstance(exp, (int, float)):
        return {"status": "unknown", "label": "Token 未含过期时间", "exp": None, "remaining_sec": None}

    exp_int = int(exp)
    now = now_ts if now_ts is not None else datetime.now(timezone.utc).timestamp()
    remaining = int(exp_int - now)
    expires_local = datetime.fromtimestamp(exp_int).astimezone().strftime("%Y-%m-%d %H:%M")

    if remaining <= 0:
        status = "expired"
        label = f"Token 已过期 ({expires_local})"
    elif remaining <= warn_before_sec:
        status = "expiring_soon"
        label = f"Token 即将过期 · 剩 {_format_remaining(remaining)}"
    else:
        status = "ok"
        label = f"Token 剩余 {_format_remaining(remaining)}"

    return {
        "status": status,
        "label": label,
        "exp": exp_int,
        "expires_at": expires_local,
        "remaining_sec": remaining,
    }

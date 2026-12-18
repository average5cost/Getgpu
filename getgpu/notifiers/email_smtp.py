"""SMTP email notifier supporting SSL (465) and STARTTLS (587)."""

from __future__ import annotations

import asyncio
import html
import smtplib
from email.message import EmailMessage

from getgpu.config import SmtpConfig


def _build_html(subject: str, body: str, badge: str) -> str:
    escaped_subject = html.escape(subject)
    escaped_body = html.escape(body).replace("\n", "<br>")
    escaped_badge = html.escape(badge)
    return (
        "<div style='font-family:Segoe UI,Microsoft YaHei,sans-serif;"
        "max-width:560px;margin:0 auto;padding:16px;border:1px solid #e5e7eb;"
        "border-radius:10px;background:#ffffff;'>"
        f"<div style='display:inline-block;padding:3px 10px;border-radius:999px;"
        f"background:#2563eb;color:#fff;font-size:12px;font-weight:600;'>{escaped_badge}</div>"
        f"<h2 style='margin:12px 0 8px;font-size:18px;color:#111827;'>{escaped_subject}</h2>"
        f"<div style='font-size:14px;line-height:1.7;color:#374151;'>{escaped_body}</div>"
        "<hr style='border:none;border-top:1px solid #f3f4f6;margin:16px 0;'>"
        "<div style='font-size:12px;color:#9ca3af;'>GetGPU · AutoDL 显卡监测与自动拿卡助手</div>"
        "</div>"
    )


def _send_sync(cfg: SmtpConfig, subject: str, body: str, badge: str) -> None:
    password = cfg.password.replace(" ", "").strip()
    if not cfg.host or not cfg.username or not password:
        raise ValueError("SMTP 配置不完整（请填写服务器、账号和授权码）")
    if not cfg.recipients:
        raise ValueError("未配置收件人邮箱 (recipients)")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.sender or cfg.username
    msg["To"] = ", ".join(cfg.recipients)
    msg.set_content(body)
    msg.add_alternative(_build_html(subject, body, badge), subtype="html")

    if cfg.use_ssl:
        server = smtplib.SMTP_SSL(cfg.host, cfg.port, timeout=15)
        try:
            server.login(cfg.username, password)
            server.send_message(msg)
        finally:
            try:
                server.quit()
            except Exception:  # noqa: BLE001
                # QQ/163 SMTP_SSL may return (-1, b'\x00\x00\x00') on QUIT after success
                try:
                    server.close()
                except Exception:  # noqa: BLE001
                    pass
    else:
        server = smtplib.SMTP(cfg.host, cfg.port, timeout=15)
        try:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(cfg.username, password)
            server.send_message(msg)
        finally:
            try:
                server.quit()
            except Exception:  # noqa: BLE001
                try:
                    server.close()
                except Exception:  # noqa: BLE001
                    pass


async def send_email(
    cfg: SmtpConfig,
    subject: str,
    body: str,
    badge: str = "GetGPU",
) -> tuple[bool, str]:
    try:
        await asyncio.to_thread(_send_sync, cfg, subject, body, badge)
        return True, f"邮件已发送至 {', '.join(cfg.recipients)}"
    except Exception as exc:  # noqa: BLE001
        return False, f"邮件发送失败: {exc}"

"""Telegram Bot API adapter (personal chats, not the broadcast channels)."""

from __future__ import annotations

from typing import Optional

import httpx

from sonar.channels.base import Inbound
from sonar.queue import PermanentError
from sonar.settings import get_settings


def _api(method: str, payload: dict) -> dict:
    token = get_settings().telegram_bot_token
    if not token:
        raise PermanentError("telegram not configured")
    r = httpx.post(f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=20)
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code == 403:
        raise PermanentError("user blocked the bot")
    if r.status_code == 429:
        raise RuntimeError(f"rate limited, retry after {data.get('parameters', {}).get('retry_after')}")
    if not data.get("ok"):
        if r.status_code == 400:
            raise PermanentError(data.get("description", "bad request"))
        raise RuntimeError(data.get("description", f"telegram error {r.status_code}"))
    return data["result"]


def send(chat_id: str, text: str, buttons: Optional[list[dict]] = None, links: Optional[list[dict]] = None,
         html: bool = False) -> str:
    keyboard = [[{"text": b["label"], "callback_data": b["data"][:64]}] for b in (buttons or [])]
    keyboard += [[{"text": l["label"], "url": l["url"]}] for l in (links or [])]
    payload = {"chat_id": chat_id, "text": text[:4096], "disable_web_page_preview": True}
    if html:
        payload["parse_mode"] = "HTML"
    if keyboard:
        payload["reply_markup"] = {"inline_keyboard": keyboard}
    return str(_api("sendMessage", payload)["message_id"])


def answer_callback(callback_id: str, text: str = "") -> None:
    try:
        _api("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})
    except Exception:
        pass  # cosmetic only


def set_webhook(url: str, secret: str) -> dict:
    return _api("setWebhook", {"url": url, "secret_token": secret, "allowed_updates": ["message", "callback_query"]})


def parse_update(update: dict) -> Optional[Inbound]:
    if "callback_query" in update:
        cq = update["callback_query"]
        frm = cq.get("from", {})
        chat = cq.get("message", {}).get("chat", {}) or frm
        return Inbound("telegram", str(chat.get("id")), frm.get("first_name", ""),
                       data=cq.get("data", ""), callback_id=cq.get("id"))
    msg = update.get("message")
    if msg and "text" in msg:
        frm = msg.get("from", {})
        return Inbound("telegram", str(msg["chat"]["id"]), frm.get("first_name", ""), text=msg["text"])
    return None

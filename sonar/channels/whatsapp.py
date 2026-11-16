"""WhatsApp Cloud API adapter.

WhatsApp rule that shapes this file: free-form messages (text, buttons) are only
allowed within 24 hours of the student's last message to us. Outside that window
the only option is a Meta-approved template, so alerts fall back to
WHATSAPP_ALERT_TEMPLATE with the text as its single body parameter.
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from sonar.channels.base import Inbound
from sonar.queue import PermanentError
from sonar.settings import get_settings

GRAPH = "https://graph.facebook.com/v21.0"
WINDOW = timedelta(hours=23, minutes=50)


def _post(payload: dict) -> str:
    s = get_settings()
    if not (s.whatsapp_token and s.whatsapp_phone_number_id):
        raise PermanentError("whatsapp not configured")
    r = httpx.post(
        f"{GRAPH}/{s.whatsapp_phone_number_id}/messages",
        json={"messaging_product": "whatsapp", **payload},
        headers={"Authorization": f"Bearer {s.whatsapp_token}"},
        timeout=20,
    )
    if r.status_code >= 500 or r.status_code == 429:
        raise RuntimeError(f"whatsapp {r.status_code}: {r.text[:300]}")
    if r.status_code >= 400:
        raise PermanentError(f"whatsapp {r.status_code}: {r.text[:300]}")
    return r.json()["messages"][0]["id"]


def in_window(last_inbound_at: Optional[datetime]) -> bool:
    return bool(last_inbound_at and datetime.now(timezone.utc) - last_inbound_at < WINDOW)


def send(
    to: str, text: str, buttons: Optional[list[dict]] = None, links: Optional[list[dict]] = None,
    last_inbound_at: Optional[datetime] = None, template_params: Optional[list[str]] = None,
) -> str:
    body = text
    if links:
        body += "\n\n" + "\n".join(f"{l['label']}: {l['url']}" for l in links)

    if not in_window(last_inbound_at):
        params = template_params or [body[:1000]]
        return _post({
            "to": to,
            "type": "template",
            "template": {
                "name": get_settings().whatsapp_alert_template,
                "language": {"code": "en"},
                "components": [{"type": "body", "parameters": [{"type": "text", "text": p} for p in params]}],
            },
        })

    if buttons:
        # Max 3 reply buttons, 20-char titles, 256-char ids.
        return _post({
            "to": to,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": body[:1024]},
                "action": {"buttons": [
                    {"type": "reply", "reply": {"id": b["data"][:256], "title": b["label"][:20]}}
                    for b in buttons[:3]
                ]},
            },
        })
    return _post({"to": to, "type": "text", "text": {"body": body[:4096], "preview_url": False}})


def verify_signature(raw_body: bytes, header: str) -> bool:
    secret = get_settings().whatsapp_app_secret
    if not secret:
        return not get_settings().is_prod  # allow unsigned only in dev
    expected = "sha256=" + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header or "")


def parse_webhook(body: dict) -> list[Inbound]:
    out: list[Inbound] = []
    for entry in body.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            names = {c["wa_id"]: c.get("profile", {}).get("name", "") for c in value.get("contacts", [])}
            for m in value.get("messages", []):
                frm = m.get("from", "")
                ev = Inbound("whatsapp", frm, names.get(frm, ""))
                if m.get("type") == "text":
                    ev.text = m["text"]["body"]
                elif m.get("type") == "interactive":
                    it = m["interactive"]
                    ev.data = (it.get("button_reply") or it.get("list_reply") or {}).get("id", "")
                elif m.get("type") == "button":  # quick-reply button on a template
                    ev.data = m["button"].get("payload", "")
                else:
                    ev.text = ""
                out.append(ev)
    return out

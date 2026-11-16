"""Chat webhooks. They verify, record, queue, and return 200 fast; all work happens
in workers, so Telegram/Meta never time out and retry on us."""

from __future__ import annotations

import hmac
import json
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse

from sonar.channels import bot, telegram, whatsapp
from sonar.settings import get_settings

router = APIRouter(prefix="/webhooks")
log = logging.getLogger("sonar.webhooks")


@router.post("/telegram")
async def telegram_hook(request: Request):
    secret = get_settings().telegram_webhook_secret
    got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if secret and not hmac.compare_digest(secret, got):
        raise HTTPException(403)
    if not secret and get_settings().is_prod:
        raise HTTPException(403)
    update = await request.json()
    ev = telegram.parse_update(update)
    if ev:
        if ev.callback_id:
            telegram.answer_callback(ev.callback_id)
        bot.handle(ev)
    return {"ok": True}


@router.get("/whatsapp")
def whatsapp_verify(request: Request):
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and hmac.compare_digest(
            q.get("hub.verify_token", ""), get_settings().whatsapp_verify_token or "\x00"):
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403)


@router.post("/whatsapp")
async def whatsapp_hook(request: Request):
    raw = await request.body()
    if not whatsapp.verify_signature(raw, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(403)
    for ev in whatsapp.parse_webhook(json.loads(raw or b"{}")):
        if ev.text or ev.data:
            bot.handle(ev)
    return {"ok": True}

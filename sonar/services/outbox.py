"""Write-then-deliver messaging.

`notify()` is called inside the transaction that changes state (a new match, an
application sent). It stores the message with an idempotency key and queues delivery.
If the transaction rolls back, no message exists; if delivery fails, the worker retries;
if the same event fires twice, the unique key drops the duplicate.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonar.models import ChannelLink, OutboxMessage
from sonar.queue import PermanentError, enqueue


def preferred_channel(s: Session, user_id: int) -> Optional[ChannelLink]:
    """The chat the student used most recently."""
    return s.scalars(
        select(ChannelLink)
        .where(ChannelLink.user_id == user_id)
        .order_by(ChannelLink.last_inbound_at.desc().nullslast(), ChannelLink.id.desc())
        .limit(1)
    ).first()


def notify(
    s: Session,
    user_id: int,
    key: str,
    text: str,
    buttons: Optional[list[dict]] = None,
    links: Optional[list[dict]] = None,
    template_params: Optional[list[str]] = None,
) -> bool:
    """buttons: [{"label": "Apply for me", "data": "a:<job>"}], links: [{"label", "url"}].
    Returns False when the student has no chat linked (they still see it on the web)."""
    link = preferred_channel(s, user_id)
    if not link:
        return False
    res = s.execute(
        insert(OutboxMessage)
        .values(
            idempotency_key=key,
            channel=link.channel,
            user_id=user_id,
            payload={
                "to": link.external_id,
                "text": text,
                "buttons": buttons or [],
                "links": links or [],
                "template_params": template_params or [],
            },
        )
        .on_conflict_do_nothing()
        .returning(OutboxMessage.id)
    )
    row = res.first()
    if row:
        enqueue(s, "deliver", {"outbox_id": row.id}, dedupe_key=f"deliver:{row.id}", max_attempts=8)
    return True


def deliver(s: Session, outbox_id: int) -> None:
    from sonar.channels import telegram, whatsapp

    msg = s.scalars(select(OutboxMessage).where(OutboxMessage.id == outbox_id).with_for_update()).first()
    if not msg or msg.status in ("sent", "dead"):
        return
    msg.attempts += 1
    p = msg.payload
    try:
        if msg.channel == "telegram":
            ref = telegram.send(p["to"], p["text"], p.get("buttons"), p.get("links"))
        elif msg.channel == "whatsapp":
            link = s.scalars(select(ChannelLink).where(
                ChannelLink.channel == "whatsapp", ChannelLink.external_id == p["to"])).first()
            ref = whatsapp.send(p["to"], p["text"], p.get("buttons"), p.get("links"),
                                last_inbound_at=link.last_inbound_at if link else None,
                                template_params=p.get("template_params"))
        else:
            raise PermanentError(f"unknown channel {msg.channel}")
    except PermanentError as e:
        msg.status = "dead"
        msg.last_error = str(e)
        return
    except Exception as e:
        msg.last_error = str(e)[:2000]
        raise
    msg.status = "sent"
    msg.provider_ref = str(ref or "")
    msg.sent_at = datetime.now(timezone.utc)

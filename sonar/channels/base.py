from dataclasses import dataclass
from typing import Optional


@dataclass
class Inbound:
    """A message or button tap from any chat channel, normalised."""

    channel: str              # telegram | whatsapp
    external_id: str          # chat id / phone number
    display_name: str = ""
    text: str = ""
    data: str = ""            # button payload, e.g. "a:<job_id>"
    callback_id: Optional[str] = None  # Telegram callback to acknowledge

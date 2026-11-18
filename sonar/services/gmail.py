"""Google OAuth (sign-in + Gmail) and sending mail from the student's own account.

Two-step consent on purpose:
1. Sign-in asks only for openid/email/profile.
2. "Connect Gmail" later asks for gmail.send + gmail.metadata (incremental auth).
Both Gmail scopes are Google "restricted" scopes: fine for up to 100 test users,
public launch needs Google's OAuth verification + CASA security assessment.
"""

from __future__ import annotations

import base64
import mimetypes
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Optional
from urllib.parse import urlencode

import httpx
from sqlalchemy.orm import Session

from sonar.models import OAuthToken
from sonar.queue import PermanentError
from sonar.security import decrypt, encrypt
from sonar.settings import get_settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"

SIGNIN_SCOPES = ["openid", "email", "profile"]
GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.metadata",
]


def redirect_uri() -> str:
    return f"{get_settings().base_url}/auth/google/callback"


def auth_url(state: str, gmail: bool = False, login_hint: str = "") -> str:
    s = get_settings()
    params = {
        "client_id": s.google_client_id,
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": " ".join(SIGNIN_SCOPES + (GMAIL_SCOPES if gmail else [])),
        "state": state,
        "include_granted_scopes": "true",
        "prompt": "consent" if gmail else "select_account",
    }
    if gmail:
        params["access_type"] = "offline"  # refresh token so we can send later
    if login_hint:
        params["login_hint"] = login_hint
    return f"{AUTH_URL}?{urlencode(params)}"


def exchange_code(code: str) -> dict:
    s = get_settings()
    r = httpx.post(TOKEN_URL, data={
        "code": code,
        "client_id": s.google_client_id,
        "client_secret": s.google_client_secret,
        "redirect_uri": redirect_uri(),
        "grant_type": "authorization_code",
    }, timeout=20)
    r.raise_for_status()
    return r.json()


def userinfo(access_token: str) -> dict:
    r = httpx.get(USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"}, timeout=20)
    r.raise_for_status()
    return r.json()


def store_tokens(s: Session, user_id: int, tok: dict, email: str) -> None:
    row = s.get(OAuthToken, (user_id, "google")) or OAuthToken(user_id=user_id, provider="google")
    row.account_email = email
    row.access_token_enc = encrypt(tok["access_token"])
    if tok.get("refresh_token"):  # only sent on first consent; keep the old one otherwise
        row.refresh_token_enc = encrypt(tok["refresh_token"])
    row.expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(tok.get("expires_in", 3600)))
    row.scopes = tok.get("scope", row.scopes or "")
    s.add(row)


def gmail_connected(s: Session, user_id: int) -> bool:
    row = s.get(OAuthToken, (user_id, "google"))
    return bool(row and row.refresh_token_enc and "gmail.send" in (row.scopes or ""))


def _access_token(s: Session, user_id: int) -> tuple[str, str]:
    row = s.get(OAuthToken, (user_id, "google"))
    if not row or not row.refresh_token_enc or "gmail.send" not in (row.scopes or ""):
        raise PermanentError("gmail not connected")
    if row.expires_at and row.expires_at > datetime.now(timezone.utc) + timedelta(seconds=60):
        return decrypt(row.access_token_enc), row.account_email
    st = get_settings()
    r = httpx.post(TOKEN_URL, data={
        "client_id": st.google_client_id,
        "client_secret": st.google_client_secret,
        "refresh_token": decrypt(row.refresh_token_enc),
        "grant_type": "refresh_token",
    }, timeout=20)
    if r.status_code == 400 and "invalid_grant" in r.text:
        row.refresh_token_enc = ""  # revoked by the student; they must reconnect
        raise PermanentError("gmail access revoked")
    r.raise_for_status()
    tok = r.json()
    row.access_token_enc = encrypt(tok["access_token"])
    row.expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(tok.get("expires_in", 3600)))
    return tok["access_token"], row.account_email


@dataclass
class Sent:
    message_id: str
    thread_id: str


def build_mime(
    sender: str, to: str, subject: str, body: str,
    attachment_path: str = "", attachment_name: str = "",
    in_reply_to: str = "", attachment_data: bytes | None = None,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)
    data = attachment_data
    if data is None and attachment_path and os.path.exists(attachment_path):
        with open(attachment_path, "rb") as f:
            data = f.read()
    if data:
        ctype = mimetypes.guess_type(attachment_name or attachment_path)[0] or "application/pdf"
        maintype, subtype = ctype.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype,
                           filename=attachment_name or os.path.basename(attachment_path) or "Resume.pdf")
    return msg.as_bytes()


def send(
    s: Session, user_id: int, to: str, subject: str, body: str,
    attachment_path: str = "", attachment_name: str = "",
    thread_id: str = "", in_reply_to: str = "",
) -> Sent:
    from sonar import resumes

    token, sender = _access_token(s, user_id)
    data = resumes.read(s, attachment_path) if attachment_path else None
    raw = base64.urlsafe_b64encode(
        build_mime(sender, to, subject, body, "", attachment_name or "Resume.pdf", in_reply_to, attachment_data=data)
    ).decode()
    payload = {"raw": raw}
    if thread_id:
        payload["threadId"] = thread_id
    r = httpx.post(f"{GMAIL}/messages/send", json=payload,
                   headers={"Authorization": f"Bearer {token}"}, timeout=30)
    if r.status_code in (400, 403) and "insufficient" in r.text.lower():
        raise PermanentError("gmail scope missing")
    r.raise_for_status()
    data = r.json()
    return Sent(data["id"], data["threadId"])


def thread_status(s: Session, user_id: int, thread_id: str) -> tuple[bool, str]:
    """(someone else replied?, Message-ID of the first message for threading follow-ups)"""
    token, me = _access_token(s, user_id)
    r = httpx.get(
        f"{GMAIL}/threads/{thread_id}",
        params=[("format", "metadata"), ("metadataHeaders", "From"), ("metadataHeaders", "Message-ID")],
        headers={"Authorization": f"Bearer {token}"}, timeout=20,
    )
    r.raise_for_status()
    first_id = ""
    replied = False
    for i, m in enumerate(r.json().get("messages", [])):
        headers = {h["name"].lower(): h["value"] for h in m.get("payload", {}).get("headers", [])}
        if i == 0:
            first_id = headers.get("message-id", "")
        if me.lower() not in headers.get("from", "").lower():
            replied = True
    return replied, first_id

"""
Telegram Broadcaster for HiringSonar.
Formats rich markdown alerts with inline interactive buttons and cold pitch templates.
"""

import time
import requests
from typing import Dict, Any, Tuple, Optional

def escape_markdown(text: str) -> str:
    """Sanitize text to prevent Telegram markdown parsing errors."""
    if not text:
        return ""
    # In Markdown mode, escape unclosed characters or use safe markdown subset
    return text.replace("*", "\\*").replace("_", "\\_").replace("[", "\\[").replace("`", "\\`")

def format_telegram_message(job: Dict[str, Any], website_url: str = "") -> Tuple[str, Dict[str, Any]]:
    """Format job dictionary into Telegram Markdown text and Inline Keyboard."""
    title = job.get("title", "Software Engineer")
    company = job.get("company", "Tech Startup")
    location = job.get("location", "Remote")
    poster_name = job.get("poster_name") or "Team Lead / Founder"
    summary = job.get("summary", "")
    cold_dm = job.get("cold_dm_pitch") or f"Hi {poster_name.split()[0] if poster_name else 'there'}, saw your post regarding the {title} role. Would love to share my portfolio and discuss fit!"
    
    tags = job.get("tags", [])
    if isinstance(tags, str):
        try:
            import json
            tags = json.loads(tags)
        except Exception:
            tags = []
            
    tags_str = " ".join([f"#{t.replace(' ', '').replace('/', '')}" for t in tags[:5]]) if tags else "#Hiring #Tech"
    
    market = job.get("market", "india")
    market_header = "🇮🇳 *NEW INDIA HIRING ALERT*" if market == "india" else "🌍 *GLOBAL / REMOTE OPENING*"
    
    featured_badge = "⭐ *FEATURED SPONSOR* ⭐\n" if job.get("is_featured") else ""
    
    text = (
        f"{featured_badge}"
        f"{market_header}\n\n"
        f"🎯 *Role:* {title}\n"
        f"🏢 *Company:* {company}\n"
        f"📍 *Location:* {location}\n"
        f"👤 *Posted by:* {poster_name}\n"
        f"🏷️ *Tags:* {tags_str}\n\n"
        f"📝 *Details:*\n{summary}\n\n"
        f"💬 *Copy-Paste Cold DM Pitch:*\n"
        f"`{cold_dm}`\n\n"
        f"⚠️ _Apply early! Founders review the first 25 applicants first._"
    )
    
    post_url = job.get("post_url", "https://linkedin.com")
    job_id = job.get("id", "")
    board_url = f"{website_url}/#job-{job_id}" if website_url else post_url
    
    inline_keyboard = {
        "inline_keyboard": [
            [
                {"text": "🚀 Open LinkedIn Post", "url": post_url},
                {"text": "🌐 View on Website", "url": board_url}
            ]
        ]
    }
    
    return text, inline_keyboard

def send_telegram_alert(
    job: Dict[str, Any],
    bot_token: str,
    channel_id: str,
    website_url: str = ""
) -> Tuple[bool, Optional[int]]:
    """
    Sends a rich job alert to the configured Telegram channel.
    Returns (success: bool, telegram_message_id: int | None).
    """
    if not bot_token or not channel_id:
        return False, None
        
    text, reply_markup = format_telegram_message(job, website_url)
    api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    
    payload = {
        "chat_id": channel_id,
        "text": text,
        "parse_mode": "Markdown",
        "disable_web_page_preview": False,
        "reply_markup": reply_markup
    }
    
    try:
        resp = requests.post(api_url, json=payload, timeout=8)
        data = resp.json()
        
        if resp.status_code == 200 and data.get("ok"):
            message_id = data.get("result", {}).get("message_id")
            print(f"[Telegram] Successfully posted alert to {channel_id} (Message ID: {message_id})")
            return True, message_id
            
        # Handle Rate Limit (Telegram error 429)
        if resp.status_code == 429:
            retry_after = data.get("parameters", {}).get("retry_after", 3)
            print(f"[Telegram] Rate limited. Waiting {retry_after}s...")
            time.sleep(retry_after)
            return send_telegram_alert(job, bot_token, channel_id, website_url)
            
        print(f"[Telegram Error] {resp.status_code} - {data.get('description')}")
        return False, None
    except Exception as e:
        print(f"[Telegram Connection Error] {e}")
        return False, None

def test_telegram_connection(bot_token: str, channel_id: str) -> Tuple[bool, str]:
    """Test Telegram Bot credentials and verify channel access."""
    if not bot_token:
        return False, "Bot token is empty in config.json"
    if not channel_id:
        return False, "Channel ID is empty in config.json"
        
    api_url = f"https://api.telegram.org/bot{bot_token}/getMe"
    try:
        resp = requests.get(api_url, timeout=6)
        data = resp.json()
        if not data.get("ok"):
            return False, f"Invalid bot token: {data.get('description')}"
            
        bot_username = data.get("result", {}).get("username")
        
        # Test sending a message to verify channel admin rights
        test_send_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        send_resp = requests.post(test_send_url, json={
            "chat_id": channel_id,
            "text": "🟢 *HiringSonar Bot Connected Successfully!*\nReady to broadcast instant hiring alerts.",
            "parse_mode": "Markdown"
        }, timeout=6)
        
        send_data = send_resp.json()
        if not send_data.get("ok"):
            return False, f"Connected to @{bot_username}, but failed to post to channel {channel_id}: {send_data.get('description')}. (Make sure your bot is added as an Administrator to the channel!)"
            
        return True, f"Success! Verified bot @{bot_username} and posted test message to {channel_id}."
    except Exception as e:
        return False, f"Network error testing Telegram: {e}"

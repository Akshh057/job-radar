"""Post fresh jobs to the public Telegram channel (TELEGRAM_CHANNEL), a few every run.

This is distribution, not alerts: anyone can join the channel, and every link carries
utm tags so PostHog shows how many visitors and signups the channel brings. Hidden jobs
(found in LinkedIn/X posts, not on portals) go first because nobody else has them.
"""

from __future__ import annotations

import html
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from sonar.channels import telegram
from sonar.models import Job
from sonar.settings import get_settings

log = logging.getLogger("sonar.broadcast")
MAX_AGE = timedelta(hours=3)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80]


def _age(dt: datetime) -> str:
    m = max(0, int((datetime.now(timezone.utc) - dt).total_seconds() // 60))
    return f"{m} min" if m < 60 else f"{m // 60} h"


def job_url(job: Job) -> str:
    base = get_settings().base_url
    return (f"{base}/jobs/{job.id}/{_slug(f'{job.title} {job.company}')}"
            "?utm_source=telegram&utm_medium=channel&utm_campaign=jobs")


ROLE_TAGS = {"software": "SoftwareJobs", "data": "DataJobs", "product": "ProductJobs", "design": "DesignJobs",
             "marketing": "MarketingJobs", "sales": "SalesJobs", "operations": "OperationsJobs",
             "finance": "FinanceJobs", "hr": "HRJobs", "business": "BusinessJobs", "consulting": "ConsultingJobs",
             "content": "ContentJobs", "growth": "GrowthJobs"}


def clean_title(title: str) -> str:
    """Career-site titles often carry internal codes: 'IN_RBIN_Senior Manager_Ops' -> 'Senior Manager Ops'."""
    t = re.sub(r"^(?:[A-Z]{2,5}_)+", "", title.strip())
    t = re.sub(r"\s*_\s*", " ", t)
    return re.sub(r"\s{2,}", " ", t).strip(" -/") or title.strip()


def _tag(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", text.title())


def message(job: Job) -> str:
    e = html.escape
    where = (job.location or "").strip(" ,") or ("Remote" if job.remote else "")
    where = re.sub(r"\s*,\s*,+\s*", ", ", where)
    lines = [f"🔥 <b>{e(clean_title(job.title))}</b>", ""]
    lines.append(f"🏢 {e(job.company)}")
    if where:
        lines.append(f"📍 {e(where[:80])}{' · Remote' if job.remote and 'remote' not in where.lower() else ''}")
    if job.stipend_min:
        lines.append(f"💰 ₹{job.stipend_min:,}/month")
    elif job.salary_range:
        lines.append(f"💰 {e(job.salary_range[:40])}")
    if job.level in ("fresher", "intern"):
        lines.append("🎓 Freshers can apply" if job.level == "fresher" else "🎓 Internship")
    lines.append(f"⏱ Posted {_age(job.posted_at)} ago")
    if job.is_hidden:
        lines += ["", "🕵️ <i>Found in a hiring post. Not on job portals, so few people will see it.</i>"]
    tags = [ROLE_TAGS.get(job.role_category or "", "")]
    tags += [_tag(c) + "Jobs" for c in (job.cities or [])[:2]]
    tags += ["Remote"] if job.remote else []
    tags += ["Freshers"] if job.level in ("fresher", "intern") else []
    tags = [t for t in dict.fromkeys(tags) if t]
    if tags:
        lines += ["", " ".join(f"#{t}" for t in tags)]
    return "\n".join(lines)


def candidates(s: Session, limit: int) -> list[Job]:
    st = get_settings()
    markets = [m.strip() for m in st.telegram_channel_markets.split(",") if m.strip()]
    since = datetime.now(timezone.utc) - MAX_AGE
    q = (select(Job).where(Job.posted_to_channel.is_(False), Job.posted_at >= since,
                           Job.company != "", Job.title != "")
         .order_by(Job.is_hidden.desc(), Job.posted_at.desc()).limit(limit))
    if markets:
        q = q.where(or_(Job.market.in_(markets), Job.market.is_(None)))
    return list(s.scalars(q))


def post_fresh_jobs(s: Session) -> int:
    st = get_settings()
    if not (st.telegram_bot_token and st.telegram_channel):
        return 0
    sent = 0
    for job in candidates(s, st.telegram_channel_batch):
        try:
            telegram.send(st.telegram_channel, message(job), html=True,
                          links=[{"label": "👉 See the job and apply", "url": job_url(job)}])
        except Exception:
            log.exception("channel post failed for %s", job.id)
            break  # a rate limit or a removed bot: stop this run, try again next run
        job.posted_to_channel = True
        sent += 1
    return sent

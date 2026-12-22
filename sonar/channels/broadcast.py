"""Post fresh jobs to the public Telegram channels, a few every run.

Two channels, each with its own rule (sonar.fields decides tech vs everything else):
  tech     TELEGRAM_CHANNEL          software, data, product, design, IT ...
  general  TELEGRAM_CHANNEL_GENERAL  sales, marketing, ops, finance, HR, support and the rest
A job goes to each channel at most once (Job.posted_channels).

Only jobs Indian job seekers can take go out (`reachable_from_india`): jobs in India, remote
jobs open to India or to Asia/APAC, and remote jobs open worldwide. A remote job locked to
another country or region ("Remote - US only", "UKI", "Remote: Marseille", "EMEA") stays off.

This is distribution, not alerts: anyone can join, and every link carries utm tags so
PostHog shows how many visitors and signups each channel brings. Hidden jobs (found in
LinkedIn/X posts, not on portals) go first because nobody else has them.
"""

from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonar import fields
from sonar.channels import telegram
from sonar.markets import INDIA_RE
from sonar.models import Job
from sonar.settings import get_settings

log = logging.getLogger("sonar.broadcast")
MAX_AGE = timedelta(hours=3)


@dataclass(frozen=True)
class Channel:
    key: str     # stored in Job.posted_channels; stays the same if the @name changes
    chat: str    # "@hiringsonar"
    field: str   # sonar.fields.TECH | OTHER


def channels() -> list[Channel]:
    st = get_settings()
    out = []
    if st.telegram_channel:
        out.append(Channel("tech", st.telegram_channel, fields.TECH))
    if st.telegram_channel_general:
        out.append(Channel("general", st.telegram_channel_general, fields.OTHER))
    return out


def channel_for(job: Job) -> str:
    """The @name of the channel this job belongs in (for the Join button on its page), or ''."""
    st = get_settings()
    if fields.of_job(job) == fields.TECH:
        return st.telegram_channel or st.telegram_channel_general
    return st.telegram_channel_general or st.telegram_channel


# ---------------------------------------------------------------- who can take the job

_MORE_INDIA = re.compile(
    r"\b(?:pan[- ]india|bharat|karnataka|maharashtra|telangana|tamil nadu|kerala|gujarat|rajasthan|punjab|haryana|"
    r"west bengal|odisha|uttar pradesh|madhya pradesh|andhra pradesh|goa|trivandrum|thiruvananthapuram|bhubaneswar|"
    r"lucknow|nagpur|vadodara|surat|mysore|mysuru|mohali|gandhinagar|visakhapatnam|vizag|bhopal|patna|ranchi|"
    r"dehradun|mangalore|mangaluru|madurai|nashik|navi mumbai|thane|ncr|delhi ncr|ist time ?zone|indian time)\b", re.I)
_ASIA = re.compile(r"\b(?:apac|asia[- ]?pacific|asia|asian time ?zones?|south asia)\b", re.I)
# In the location or title these alone mean anyone can apply.
_GLOBAL_HEAD = re.compile(r"\b(?:worldwide|world ?wide|anywhere|global(?:ly)?|international|all countries|"
                          r"any country|any location|wfa)\b", re.I)
# In the description only explicit phrases count ("enterprises worldwide" says nothing about hiring).
_GLOBAL_TEXT = re.compile(
    r"work (?:from|remotely from) anywhere|anywhere in the world|from any(?:where| country| location)|"
    r"location:\s*(?:remote\s*[-(,/]?\s*)?(?:worldwide|anywhere|global)|remote\s*[-(:/,]\s*(?:worldwide|anywhere|global)|"
    r"(?:worldwide|global(?:ly)?)[- ]remote|remote[- ](?:worldwide|globally)|"
    r"(?:open to|hire|hiring|welcome|accept(?:ing)?) (?:candidates |applicants |people |talent )?(?:from )?"
    r"(?:anywhere|all over the world|around the world|any country|all countries|worldwide|across the globe)|"
    r"(?:100%|fully|completely) remote,? (?:worldwide|anywhere|global)|we are (?:a )?(?:fully )?distributed(?: team)? across the (?:world|globe)",
    re.I)
_FOREIGN = re.compile(
    r"\b(?:united states|u\.s\.a?\.?|usa|us|north america|americas|canada|canadian|mexico|latam|latin america|"
    r"south america|central america|caribbean|brazil|argentina|colombia|chile|peru|uruguay|costa rica|"
    r"uk|uki|u\.k\.|united kingdom|england|scotland|wales|ireland|britain|british|emea|europe|european|eu|eea|"
    r"dach|nordics?|benelux|cee|germany|deutschland|france|french|spain|spanish|portugal|italy|netherlands|"
    r"belgium|switzerland|austria|poland|czechia|czech republic|romania|hungary|bulgaria|greece|croatia|serbia|"
    r"ukraine|belarus|moldova|latvia|lithuania|estonia|sweden|norway|denmark|finland|iceland|türkiye|turkey|"
    r"israel|uae|dubai|abu dhabi|saudi arabia|ksa|qatar|kuwait|bahrain|oman|egypt|morocco|nigeria|kenya|"
    r"south africa|africa|middle east|mena|gcc|australia|new zealand|anz|oceania|singapore|japan|tokyo|korea|"
    r"seoul|china|hong kong|taiwan|philippines|manila|indonesia|jakarta|vietnam|thailand|bangkok|malaysia|"
    r"kuala lumpur|pakistan|bangladesh|sri lanka|nepal|"
    r"london|manchester|berlin|munich|hamburg|frankfurt|cologne|köln|düsseldorf|paris|marseille|aix|lyon|"
    r"toulouse|bordeaux|nantes|lille|madrid|barcelona|lisbon|milan|rome|amsterdam|rotterdam|dublin|zurich|"
    r"geneva|vienna|warsaw|krakow|prague|budapest|bucharest|stockholm|oslo|copenhagen|helsinki|brussels|"
    r"toronto|vancouver|montreal|ottawa|calgary|sydney|melbourne|brisbane|auckland|"
    r"new york|nyc|san francisco|bay area|seattle|austin|boston|chicago|los angeles|denver|atlanta|miami|dallas|"
    r"houston|california|texas|florida|washington|colorado|illinois|massachusetts|georgia|virginia|"
    r"est|edt|pst|pdt|cst|cet|cest|bst|gmt|utc[+-]\d+)\b"
    r"|\((?:m/w/d|w/m/d|f/m/d|m/f/d|f/m/x|m/f/x|h/f|f/h|all genders)\)|\bwerkstudent\b"
    r"|,\s*(?:CA|NY|TX|WA|MA|IL|CO|FL|GA|VA|NC|NJ|PA|OR|AZ|UT|DC|ON|BC|AB|QC|NS)\b", re.I)
# Description phrases that lock a remote job to somewhere else.
_RESTRICTED_TEXT = re.compile(
    r"(?:must|need to|required to|should) (?:be |currently )?(?:live|living|reside|residing|located|based|be based|"
    r"be located|work) (?:in|within|from) (?!india|asia|apac|anywhere)|"
    r"(?:only|exclusively) (?:open to|accepting|considering|hiring) (?:candidates |applicants |people )?(?:who are )?"
    r"(?:in|from|based in|located in|residing in) (?!india|asia|apac)|"
    r"\b(?:us|u\.s\.|usa|uk|eu|emea|latam|canada|europe)[- ]only\b|"
    r"(?:legally )?(?:authori[sz]ed|eligible|permitted) to work in (?:the )?(?!india)\w|"
    r"work authori[sz]ation (?:in|for) (?:the )?(?!india)\w|right to work in (?:the )?(?!india)\w|"
    r"\b(?:us|u\.s\.) citizens?(?:hip)?\b|security clearance|"
    r"(?:candidates|applicants) (?:must|should) be (?:in|from|based in|located in) (?!india|asia|apac)",
    re.I)
_OPEN_TO_INDIA = re.compile(
    r"(?:open to|hiring (?:in|from)|hire (?:in|from)|(?:candidates|applicants|people|talent) (?:in|from|based in)|"
    r"based in|located in|remote\s*[-–:(,/]?)\s*(?:[\w,/&]+ ){0,3}?(?:india|apac|asia)\b", re.I)
# South-East Asia, ASEAN: a region that leaves India out.
_SEA = re.compile(r"\b(?:south[- ]?east asia|se asia|sea region|asean)\b", re.I)
_REMOTE = re.compile(r"\b(?:remote|remoto|remota|work from home|wfh|home ?office|telecommute|distributed)\b", re.I)


def _location_lines(text: str) -> str:
    """'Location: ...' lines in the post (feeds put the allowed countries there)."""
    return " ".join(re.findall(r"(?im)^\s*(?:location|locations|based in|region|country)s?\s*[:\-]\s*(.+)$", text or ""))


def reachable_from_india(job: Job) -> bool:
    """Can someone in India take this job? India, remote within India or Asia/APAC, or remote worldwide."""
    loc, title = job.location or "", job.title or ""
    text = (job.raw_text or job.summary or "")[:4000]
    head = f"{loc} | {title} | {_location_lines(text)}"
    if job.market == "india" or INDIA_RE.search(head) or _MORE_INDIA.search(head):
        return True
    remote = bool(job.remote or _REMOTE.search(f"{loc} {title}"))
    if not remote:
        return False  # on-site outside India
    if _ASIA.search(head) and not _SEA.search(head):
        return True
    if _FOREIGN.search(head) or _SEA.search(head):  # "Remote - US", "Strategic Account Executive (UKI)", "Remote: Marseille"
        return False
    if _OPEN_TO_INDIA.search(text):
        return True
    if _RESTRICTED_TEXT.search(text):
        return False
    return bool(_GLOBAL_HEAD.search(head) or _GLOBAL_TEXT.search(text))


# ---------------------------------------------------------------- the post

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80]


def _age(dt: datetime) -> str:
    m = max(0, int((datetime.now(timezone.utc) - dt).total_seconds() // 60))
    return f"{m} min" if m < 60 else f"{m // 60} h"


def job_url(job: Job, channel: str = "jobs") -> str:
    base = get_settings().base_url
    return (f"{base}/jobs/{job.id}/{_slug(f'{job.title} {job.company}')}"
            f"?utm_source=telegram&utm_medium=channel&utm_campaign={channel}")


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


def experience(job: Job) -> str:
    """'Internship', 'Freshers', '2+ years', 'Experienced', or '' when the post doesn't say."""
    if job.level == "intern" or job.job_type == "internship":
        return "Internship"
    if job.min_years is not None:
        return "Freshers" if job.min_years <= 0 else f"{job.min_years}+ years"
    if job.level == "fresher":
        return "Freshers"
    if job.level == "experienced":
        return "Experienced"
    return ""


# (label, pattern). Order is the order shown. Case matters for the short forms (BE, MBA) so
# "be" the verb and "ba" in words never count.
_DEGREES = [
    # "BE" only next to a slash, comma, bracket or branch, so "WE WILL BE HIRING" never counts.
    ("B.Tech/B.E.", re.compile(r"(?i:\bB\.?\s?Tech\b|\bB\.\s?E\.(?=[\s,/)]|$)|\bBachelor of (?:Technology|Engineering)\b)"
                               r"|(?<![\w.])BE(?=\s*(?:/|,|\(|in\b|-\s*(?:CS|IT|EC|EE|Mech|Civil)))|(?<=/)BE\b")),
    ("M.Tech/M.E.", re.compile(r"\bM\.?\s?Tech\b|\bM\.\s?E\.(?=[\s,/)]|$)|\bMaster of (?:Technology|Engineering)\b", re.I)),
    ("MCA", re.compile(r"\bMCA\b")),
    ("BCA", re.compile(r"\bBCA\b")),
    ("B.Sc", re.compile(r"\bB\.?\s?Sc\.?\b", re.I)),
    ("M.Sc", re.compile(r"\bM\.?\s?Sc\.?\b", re.I)),
    ("B.Com", re.compile(r"\bB\.?\s?Com\b(?!\w)", re.I)),
    ("M.Com", re.compile(r"\bM\.?\s?Com\b(?!\w)", re.I)),
    ("MBA/PGDM", re.compile(r"\bMBA\b|\bPGDM\b|\bPGDBM\b")),
    ("BBA", re.compile(r"\bBBA\b|\bBMS\b")),
    ("CA", re.compile(r"\bChartered Accountant\b|\bCA (?:Inter|Final|qualified)\b|\bqualified CA\b", re.I)),
    ("PhD", re.compile(r"\bPh\.?\s?D\b", re.I)),
]
_ANY_DEGREE = re.compile(r"\bany (?:graduate|degree|graduation|bachelor'?s?|stream|discipline)\b|"
                         r"\bgraduates? (?:in|from) any (?:stream|discipline|field)\b|\bgraduation in any\b", re.I)
_BACHELORS = re.compile(r"\bbachelor'?s?(?: degree)?\b", re.I)
_MASTERS = re.compile(r"\bmaster'?s?(?: degree)\b", re.I)
_CS = re.compile(r"\b(?:computer science|CSE|information technology|computer engineering)\b", re.I)


# Short forms (BCA, MBA, BE...) are also team names and acronyms ("employees (BCA, M&SS)"), so
# they only count on lines about qualifications. Spelled-out degrees count anywhere.
_SHORT = {"B.Tech/B.E.", "M.Tech/M.E.", "MCA", "BCA", "MBA/PGDM", "BBA", "CA"}
_EDU_LINE = re.compile(r"qualification|education|degree|eligib|graduat|bachelor|master|pass(?:ed)?[- ]?out|batch|"
                       r"pursuing|background in|or equivalent|freshers?|candidates? with|institute|university|college|"
                       r"\b(?:B\.?\s?Tech|BE|MCA|BCA|MBA|BBA|PGDM)\s*/|"
                       r"\b(?:B\.?\s?Tech|BE|MCA|BCA|MBA|BBA|PGDM)\s+(?:from|in|degree|graduates?|holders?|with|students?)\b",
                       re.I)


def _education_text(text: str) -> str:
    lines = text.splitlines()
    keep = []
    for i, line in enumerate(lines):
        if _EDU_LINE.search(line):
            keep += lines[i:i + 3]  # a "Qualification:" heading is often followed by the list
    return "\n".join(keep)


def degree(job: Job) -> str:
    """The degree the post asks for, e.g. 'B.Tech/B.E., MCA' or 'Any graduate'. '' when it doesn't say."""
    text = (job.raw_text or "")[:6000]
    if not text:
        return ""
    edu = _education_text(text)
    found = [label for label, rx in _DEGREES if rx.search(edu if label in _SHORT else text)]
    if found:
        return ", ".join(found[:4])
    if _ANY_DEGREE.search(text):
        return "Any graduate"
    if _BACHELORS.search(text):
        return "Bachelor's in CS/IT" if _CS.search(text) else "Bachelor's degree"
    if _MASTERS.search(text):
        return "Master's degree"
    return ""


def _short(text: str, n: int = 60) -> str:
    """Cut at a word boundary, not mid-word."""
    text = text.strip()
    if len(text) <= n:
        return text
    return text[:n].rsplit(" ", 1)[0].rstrip(" ,(-") + "…"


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
        lines.append(f"💰 {e(_short(job.salary_range))}")
    exp = experience(job)
    if exp == "Internship":
        lines.append("🎓 Internship")
    elif exp == "Freshers":
        lines.append("🎓 Freshers can apply")
    elif exp:
        lines.append(f"💼 Experience: {exp}")
    deg = degree(job)
    if deg:
        lines.append(f"📜 Degree: {e(deg)}")
    lines.append(f"⏱ Posted {_age(job.posted_at)} ago")
    if job.is_hidden:
        lines += ["", "🕵️ <i>Found in a hiring post. Not on job portals, so few people will see it.</i>"]
    # The role tag must agree with the channel: no #SoftwareJobs on a plant manager's post.
    role = job.role_category or ""
    tech_role = role in ("software", "data", "product", "design")
    tags = [ROLE_TAGS.get(role, "") if tech_role == (fields.of_job(job) == fields.TECH) else ""]
    tags += [_tag(c) + "Jobs" for c in (job.cities or [])[:2]]
    tags += ["Remote"] if job.remote else []
    tags += ["Freshers"] if exp in ("Freshers", "Internship") else []
    tags = [t for t in dict.fromkeys(tags) if t]
    if tags:
        lines += ["", " ".join(f"#{t}" for t in tags)]
    return "\n".join(lines)


# ---------------------------------------------------------------- posting

def candidates(s: Session, ch: Channel, limit: int) -> list[Job]:
    since = datetime.now(timezone.utc) - MAX_AGE
    rows = s.scalars(select(Job).where(~Job.posted_channels.contains([ch.key]), Job.posted_at >= since, Job.rank > 0,
                                       Job.company != "", Job.title != "")
                     .order_by(Job.is_hidden.desc(), Job.posted_at.desc()).limit(600))
    out = []
    for job in rows:
        if fields.of_job(job) == ch.field and reachable_from_india(job):
            out.append(job)
            if len(out) >= limit:
                break
    return out


def post_fresh_jobs(s: Session) -> int:
    st = get_settings()
    if not st.telegram_bot_token:
        return 0
    sent = 0
    for ch in channels():
        for job in candidates(s, ch, st.telegram_channel_batch):
            try:
                telegram.send(ch.chat, message(job), html=True,
                              links=[{"label": "👉 See the job and apply", "url": job_url(job, ch.key)}])
            except Exception:
                log.exception("channel post failed for %s in %s", job.id, ch.chat)
                break  # a rate limit or a removed bot: stop this channel, try again next run
            job.posted_channels = [*(job.posted_channels or []), ch.key]
            job.posted_to_channel = True
            sent += 1
    return sent

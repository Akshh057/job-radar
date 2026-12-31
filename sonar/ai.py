"""Every AI call in the product lives here (Google Gemini, with Groq as the backup).

Cost model: the model reads each *job* once (extract_job) and each *resume* once
(parse_resume). Matching students to jobs is then plain SQL + scoring in
sonar/matching.py, so usage grows with the number of jobs, not jobs x students.
Writing calls (applications, referral asks, follow-ups) only run when a student
asks for that action.

We run on the Gemini free tier for now, so every call goes through a small
per-process rate limiter (AI_RPM). When a model is out of quota or busy, the call moves
on to the next one (Gemini, then each Groq model in GROQ_MODELS); only when all fail
does it raise, and the task queue retries the task later with backoff.

When neither GEMINI_API_KEY nor GROQ_API_KEY is set, every function degrades to a heuristic or a
template, so the pipeline still runs end to end in development.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import contextmanager
from typing import Literal, Optional, get_args

from pydantic import BaseModel, Field, field_validator

from sonar.settings import get_settings

log = logging.getLogger("sonar.ai")

ROLE_CATEGORIES = [
    "software", "data", "product", "design", "marketing", "growth", "sales",
    "business", "operations", "finance", "consulting", "hr", "content", "other",
]
RoleCategory = Literal[
    "software", "data", "product", "design", "marketing", "growth", "sales",
    "business", "operations", "finance", "consulting", "hr", "content", "other",
]

_client = None


def client():
    global _client
    if _client is None:
        from google import genai
        from google.genai import types

        _client = genai.Client(
            api_key=get_settings().gemini_api_key,
            http_options=types.HttpOptions(timeout=30_000),
        )
    return _client


def set_client(c) -> None:
    """Swap in a fake client (tests)."""
    global _client
    _client = c
    _resting.clear()


class _RateLimiter:
    """Sliding one-minute window shared by all threads in this process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._calls: deque[float] = deque()

    def wait(self, rpm: int, max_wait: Optional[float] = None) -> None:
        if rpm <= 0:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                while self._calls and now - self._calls[0] >= 60:
                    self._calls.popleft()
                if len(self._calls) < rpm:
                    self._calls.append(now)
                    return
                sleep_for = 60 - (now - self._calls[0])
            if max_wait is not None and sleep_for > max_wait:
                raise TimeoutError("rate limit window busy")
            time.sleep(max(sleep_for, 0.05))


_limiter = _RateLimiter()


TRANSIENT_CODES = {500, 502, 503, 504}
BUSY_CODES = {429} | TRANSIENT_CODES
TRANSIENT_COOLDOWN = 45  # brief pause after a gateway/5xx blip so one 504 doesn't bench Gemini for 10 min
QUOTA_COOLDOWN = 600     # seconds a model sits out after saying it's out of quota

_groq_limiter = _RateLimiter()
_resting: dict[str, float] = {}  # "provider:model" -> monotonic time it may be tried again
_groq_http = None


def set_groq_http(c) -> None:
    """Swap in a fake HTTP client for Groq (tests)."""
    global _groq_http
    _groq_http = c
    _resting.clear()


def _code(e: Exception):
    return getattr(e, "code", None) or getattr(getattr(e, "response", None), "status_code", None)


def _gemini(model: str, schema: type[BaseModel], system: str, user: str, temperature: float,
            max_wait: Optional[float] = None):
    from google.genai import types

    _limiter.wait(get_settings().ai_rpm, max_wait=max_wait)
    resp = client().models.generate_content(model=model, contents=user, config=types.GenerateContentConfig(
        system_instruction=system, response_mime_type="application/json",
        response_schema=schema, temperature=temperature))
    parsed = resp.parsed
    if parsed is None:
        # Blocked by safety filters or the output didn't match the schema.
        raise ValueError("model returned no structured output")
    return schema.model_validate(parsed) if isinstance(parsed, dict) else parsed


def _groq(model: str, schema: type[BaseModel], system: str, user: str, temperature: float,
          max_wait: Optional[float] = None):
    """Groq's OpenAI-compatible chat API with a JSON schema; the reply is checked with pydantic."""
    import httpx

    global _groq_http
    if _groq_http is None:
        _groq_http = httpx.Client(base_url="https://api.groq.com/openai/v1", timeout=60)
    _groq_limiter.wait(get_settings().groq_rpm, max_wait=max_wait)
    body = {
        "model": model, "temperature": temperature, "max_completion_tokens": 3000,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        # Best-effort mode: strict mode needs every field required, which our schemas don't do.
        "response_format": {"type": "json_schema", "json_schema": {
            "name": schema.__name__, "schema": schema.model_json_schema(), "strict": False}},
    }
    if model.startswith("openai/gpt-oss"):
        body["reasoning_effort"] = "low"  # reading a post needs little thinking; saves tokens
    elif model.startswith("qwen/"):
        body["reasoning_effort"] = "none"  # avoid burning completion tokens on chain-of-thought -> 400 json_validate_failed
    r = _groq_http.post("/chat/completions", json=body,
                        headers={"Authorization": f"Bearer {get_settings().groq_api_key}"})
    r.raise_for_status()
    return schema.model_validate_json(r.json()["choices"][0]["message"]["content"])


def _rest_for(e: Exception) -> float:
    """How long a busy model sits out: the provider's own Retry-After when it sends one
    (Groq's per-minute token limit resets in under a minute), a short pause on 5xx/504
    blips, a 1-minute pause on per-minute 429s, else QUOTA_COOLDOWN."""
    headers = getattr(getattr(e, "response", None), "headers", None) or {}
    try:
        return min(max(float(headers.get("retry-after", "")), 1.0), 3600.0)
    except (TypeError, ValueError):
        pass
    if _code(e) in TRANSIENT_CODES:
        return TRANSIENT_COOLDOWN
    msg = str(e).lower()
    if any(k in msg for k in ("per minute", "rpm", "tpm", "rate_limit_exceeded")):
        return 60.0
    return QUOTA_COOLDOWN


def _error_text(e: Exception) -> str:
    """The exception plus the provider's response body (Groq puts "requests per day" there)."""
    out = str(e)
    resp = getattr(e, "response", None)
    if resp is not None:
        try:
            out += " " + resp.text[:400]
        except Exception:
            pass
    return out


def _is_daily_quota(e: Exception) -> bool:
    msg = _error_text(e).lower()
    return _code(e) == 429 and any(k in msg for k in ("per day", "perday", "(rpd)", "(tpd)"))


# ---- daily budget, shared by the web and worker processes through the rate_limits table.
# On 20 Dec the worker spent Gemini's whole day (500 requests) reading scraped posts within
# hours of the midnight-Pacific reset, then every Groq model's 100, so drafts and tailoring
# for people on the site fell back to templates. Background calls now stop at a share of
# each model's day, and a "daily quota exceeded" answer benches the model in every process.

def _day_start(provider: str, now: Optional[datetime] = None) -> datetime:
    """Start of the provider's quota day, in UTC: Gemini resets at midnight Pacific, Groq UTC."""
    now = now or datetime.now(timezone.utc)
    if provider == "gemini":
        local = now.astimezone(ZoneInfo("America/Los_Angeles"))
        return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def _budget(provider: str, model: str) -> tuple[int, bool]:
    """(requests counted today, benched for the day). Never raises: no database, no budget."""
    try:
        from sqlalchemy import text

        from sonar.db import session_scope

        key = f"ai_day:{provider}:{model}"
        with session_scope() as s:
            rows = dict(s.execute(text(
                "SELECT key, count FROM rate_limits WHERE key IN (:k, :o) AND window_start = :w"
            ), {"k": key, "o": key + ":out", "w": _day_start(provider)}).all())
        return rows.get(key, 0), bool(rows.get(key + ":out"))
    except Exception:
        log.debug("AI budget read failed", exc_info=True)
        return 0, False


def _budget_add(provider: str, model: str, out: bool = False) -> None:
    try:
        from sqlalchemy import text

        from sonar.db import session_scope

        key = f"ai_day:{provider}:{model}" + (":out" if out else "")
        with session_scope() as s:
            s.execute(text(
                "INSERT INTO rate_limits (key, window_start, count) VALUES (:k, :w, 1) "
                "ON CONFLICT (key, window_start) DO UPDATE SET count = rate_limits.count + 1"
            ), {"k": key, "w": _day_start(provider)})
    except Exception:
        log.debug("AI budget write failed", exc_info=True)


def _over_budget(provider: str, model: str, background: bool) -> bool:
    used, out = _budget(provider, model)
    if out:
        return True
    limit = get_settings().ai_daily_limit_map.get(model)
    if not limit:
        return False
    cap = int(limit * get_settings().ai_background_share) if background else limit
    return used >= cap


def _until_next_day(provider: str) -> float:
    now = datetime.now(timezone.utc)
    return max(60.0, (_day_start(provider, now + timedelta(days=1)) - now).total_seconds())


def _chain(writer: bool) -> list[tuple[str, str]]:
    """(provider, model) to try in order: Gemini first, then each Groq model."""
    s = get_settings()
    out = []
    if s.gemini_api_key:
        out += [("gemini", s.ai_model_writer)] if writer else []
        out += [("gemini", s.ai_model_fast)]
    if s.groq_api_key:
        out += [("groq", m) for m in s.groq_model_list]
    return out


_limit = threading.local()
_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="ai")
WEB_MODEL_TIMEOUT = 6.0  # per-model cap inside a web request so a slow model fails over to backup
TIMEOUT_COOLDOWN = 120   # seconds a timed-out model rests before we try it again


@contextmanager
def time_limit(seconds: float):
    """Inside a web request: give up on the models after `seconds` instead of keeping the person
    waiting. Writers then fall back to a plain template; background tasks never set this."""
    prev = getattr(_limit, "until", None)
    _limit.until = time.monotonic() + seconds
    try:
        yield
    finally:
        _limit.until = prev


def _remaining() -> float | None:
    until = getattr(_limit, "until", None)
    return None if until is None else until - time.monotonic()


def _parse(schema: type[BaseModel], system: str, user: str, writer: bool = False,
           background: bool = False):
    """One structured call. Tries Gemini, then each Groq model, skipping any that recently
    ran out of quota. `writer` starts with the better (slower) Gemini model. `background`
    work (nobody waiting on it) only uses its share of each model's day. If every model
    fails, the last error is raised so the task queue retries later."""
    temperature = 0.6 if writer else 0.2
    last: Exception | None = None
    now = time.monotonic()
    for provider, model in _chain(writer):
        key = f"{provider}:{model}"
        if _resting.get(key, 0) > now:
            continue
        if _over_budget(provider, model, background):
            last = last or RuntimeError(f"no AI model available ({key} daily {'background share' if background else 'quota'} used)")
            continue
        left = _remaining()
        if left is not None and left < 1:
            last = last or TimeoutError("the AI models took too long")
            break
        try:
            call = _gemini if provider == "gemini" else _groq
            if left is None:
                out = call(model, schema, system, user, temperature)
            else:
                step = min(left, WEB_MODEL_TIMEOUT)
                out = _pool.submit(call, model, schema, system, user, temperature,
                                   max(0.2, step - 0.5)).result(timeout=step)
            _budget_add(provider, model)
            return out
        except (FutureTimeout, TimeoutError):
            last = TimeoutError(f"{key} took longer than the time limit")
            _resting[key] = time.monotonic() + TIMEOUT_COOLDOWN
            log.warning("%s too slow for a web request (%.1fs); trying next model", key, step)
            continue
        except Exception as e:
            last = e
            if _is_daily_quota(e):
                # Out for the day: bench it here and, through the table, in every process.
                _resting[key] = time.monotonic() + _until_next_day(provider)
                _budget_add(provider, model, out=True)
            elif _code(e) in BUSY_CODES:
                _resting[key] = time.monotonic() + _rest_for(e)
            detail = _code(e) or e
            resp = getattr(e, "response", None)
            if _code(e) == 400 and resp is not None:
                try:
                    detail = f"400: {resp.text[:160]}"
                except Exception:
                    pass
            log.warning("%s failed (%s), trying the next model", key, detail)
    raise last or RuntimeError("no AI model available")


# ---------------------------------------------------------------- jobs

TrackKey = Literal[
    "frontend", "backend", "fullstack", "mobile", "ai", "devops", "qa",
    "security", "erp", "hardware", "support", "management", "research",
]
DomainKey = Literal[
    "fintech", "ecommerce", "saas_b2b", "ai_llm", "devtools_infra", "consumer_social",
    "healthtech", "edtech", "logistics_mobility", "cybersecurity", "gaming_media",
    "web3_crypto", "travel_hospitality", "proptech",
]
WorkThemeKey = Literal[
    "ui_components", "frontend_architecture", "web_performance", "interactive_viz",
    "api_microservices", "distributed_systems", "databases_storage", "payments_integrations",
    "end_to_end_product", "mobile_apps", "llm_agents", "ml_modeling", "data_pipelines",
    "bi_analytics", "cloud_infra", "sre_reliability", "test_automation", "app_security",
    "embedded_firmware", "product_strategy", "ux_product_design", "growth_marketing",
    "b2b_sales", "ops_supply_chain", "finance_accounting", "recruiting_hr",
]


_ROLE_SET = set(ROLE_CATEGORIES)
_TRACK_SET = set(get_args(TrackKey))
_DOMAIN_SET = set(get_args(DomainKey))
_THEME_SET = set(get_args(WorkThemeKey))
_JOB_TYPE_MAP = {
    "internship": "internship", "intern": "internship",
    "full_time": "full_time", "full-time": "full_time", "full time": "full_time", "fulltime": "full_time", "permanent": "full_time",
    "contract": "contract", "contractor": "contract", "freelance": "contract", "part_time": "contract", "part-time": "contract",
    "unknown": "unknown",
}
_LEVEL_MAP = {
    "intern": "intern", "internship": "intern", "student": "intern",
    "fresher": "fresher", "entry": "fresher", "entry_level": "fresher", "entry-level": "fresher",
    "junior": "fresher", "graduate": "fresher", "new_grad": "fresher", "new grad": "fresher",
    "experienced": "experienced", "mid": "experienced", "senior": "experienced", "lead": "experienced", "staff": "experienced",
    "unknown": "unknown",
}


def _filter_allowed(v, allowed: set[str]) -> list[str]:
    if not isinstance(v, list):
        return []
    out: list[str] = []
    for x in v:
        if isinstance(x, str):
            k = x.strip().lower().replace("-", "_").replace(" ", "_")
            if k in allowed and k not in out:
                out.append(k)
    return out


class JobFields(BaseModel):
    is_job_opening: bool = Field(description="False for rants, advice posts, job-seeker posts, or 'open to work' posts")
    title: str = ""
    company: str = Field(default="", description="Hiring company. Empty if unknown; never the poster's own name")
    role_category: RoleCategory = "other"
    tracks: list[TrackKey] = Field(
        default_factory=list,
        description="For tech roles: the actual engineering discipline(s) required (1-2). Distinguish frontend "
                    "(UI/React/Vue/CSS), backend (APIs/Node.js/Go/Java/databases/services), and fullstack "
                    "(genuinely both frontend and backend). Empty for non-tech or truly general SWE roles.",
    )
    domains: list[DomainKey] = Field(
        default_factory=list,
        description="0-3 industry or business domains this company/role operates in (only if clearly stated).",
    )
    work_themes: list[WorkThemeKey] = Field(
        default_factory=list,
        description="0-5 concrete kinds of work the person will actually do in this role.",
    )
    job_type: Literal["internship", "full_time", "contract", "unknown"] = "unknown"
    level: Literal["intern", "fresher", "experienced", "unknown"] = "unknown"
    min_years: Optional[int] = Field(default=None, description="Minimum years of experience asked for")
    cities: list[str] = Field(default_factory=list, description="Indian or global city names, canonical spelling e.g. Bengaluru, Gurugram")
    remote: bool = False
    skills: list[str] = Field(default_factory=list, description="Up to 8 concrete skills/tools, lowercase")
    stipend_min_inr_month: Optional[int] = None
    stipend_max_inr_month: Optional[int] = None
    pay_text: str = Field(default="", description="Pay as written in the post, if any")
    apply_email: str = ""
    apply_link: str = ""
    summary: str = Field(default="", description="Two plain sentences: what the role is and who should apply")
    scam_signals: list[str] = Field(
        default_factory=list,
        description="Signs this is a scam or fake listing: fees asked of candidates, earn-per-day pitches, "
                    "task schemes, guaranteed jobs, impersonated companies. Empty if none.",
    )

    @field_validator("role_category", mode="before")
    @classmethod
    def _norm_role(cls, v):
        k = (v or "").strip().lower() if isinstance(v, str) else ""
        return k if k in _ROLE_SET else "other"

    @field_validator("job_type", mode="before")
    @classmethod
    def _norm_job_type(cls, v):
        k = (v or "").strip().lower() if isinstance(v, str) else ""
        return _JOB_TYPE_MAP.get(k, "unknown")

    @field_validator("level", mode="before")
    @classmethod
    def _norm_level(cls, v):
        k = (v or "").strip().lower() if isinstance(v, str) else ""
        return _LEVEL_MAP.get(k, "unknown")

    @field_validator("tracks", mode="before")
    @classmethod
    def _norm_tracks(cls, v):
        return _filter_allowed(v, _TRACK_SET)

    @field_validator("domains", mode="before")
    @classmethod
    def _norm_domains(cls, v):
        return _filter_allowed(v, _DOMAIN_SET)

    @field_validator("work_themes", mode="before")
    @classmethod
    def _norm_themes(cls, v):
        return _filter_allowed(v, _THEME_SET)

    @field_validator("title", "company", "pay_text", "apply_email", "apply_link", "summary", mode="before")
    @classmethod
    def _norm_str(cls, v):
        return "" if v is None else str(v)

    @field_validator("cities", "skills", "scam_signals", mode="before")
    @classmethod
    def _norm_list(cls, v):
        return [] if v is None else v


_JOB_SYSTEM = (
    "You read social media posts (LinkedIn, X, Hacker News) and pull out a structured job "
    "opening. Posts are noisy: hashtags, emoji, the poster's name repeated. Only report what "
    "the post says; leave text fields empty rather than guessing, and use 'other' or 'unknown' "
    "for enum fields (role_category, job_type, level) when not a job opening or unspecified. "
    "Convert any stipend to INR per month (LPA salaries: divide by 12). A post asking for "
    "referrals or announcing a new job is not an opening."
)


def extract_job(raw_text: str, poster_name: str = "", poster_headline: str = "", url: str = "") -> Optional[JobFields]:
    if not get_settings().ai_enabled:
        return None
    user = f"Poster: {poster_name}\nPoster headline: {poster_headline}\nURL: {url}\n\nPost:\n{raw_text[:3500]}"
    return _parse(JobFields, _JOB_SYSTEM, user, background=True)


class _NumberedJob(JobFields):
    post: int = Field(description="The number of the post this entry is about")


class _JobBatch(BaseModel):
    jobs: list[_NumberedJob] = Field(description="Exactly one entry for every post, openings or not")


def extract_jobs(posts: list[dict]) -> dict[int, JobFields]:
    """Several posts in one call, since the free tiers count calls: {place in the list: fields}. A post the model
    skipped is missing from the answer."""
    if len(posts) == 1:
        p = posts[0]
        f = extract_job(p["raw_text"], p.get("poster_name", ""), p.get("poster_headline", ""), p["post_url"])
        return {0: f} if f is not None else {}
    user = "\n\n".join(
        f"=== POST {i} ===\nPoster: {p.get('poster_name', '')}\nPoster headline: {p.get('poster_headline', '')}\n"
        f"URL: {p['post_url']}\n\n{p['raw_text'][:2500]}" for i, p in enumerate(posts, 1))
    got = _parse(_JobBatch, _JOB_SYSTEM + " You get several separate posts, each under its number. Return one entry for "
                 "every post with that number in `post`. Never carry a detail from one post into another.", user, background=True)
    return {j.post - 1: j for j in got.jobs if 1 <= j.post <= len(posts)}


# ---------------------------------------------------------------- resumes

class ProofPoint(BaseModel):
    title: str = Field(default="", description="Short name of the project or role, e.g. 'Payment Queue Service'")
    summary: str = Field(default="", description="One concrete sentence of what they built/shipped and any real metric from the resume")
    skills: list[str] = Field(default_factory=list, description="Up to 6 lowercase technologies/tools used in this project")


class ResumeProfile(BaseModel):
    name: str
    email: str = ""
    college: str = ""
    degree: str = ""
    grad_year: Optional[int] = None
    years_experience: Optional[int] = Field(
        default=None, description="Years of full-time work after studies, rounded down. Internships and "
                                  "college projects don't count: 0 for a student or fresher")
    skills: list[str] = Field(description="Up to 20 skills/tools, lowercase")
    core_skills: list[str] = Field(
        default_factory=list,
        description="Up to 12 technologies/tools central to the actual work and projects they delivered in their "
                    "experience section (NOT tools merely listed once in a skills line), lowercase.",
    )
    secondary_skills: list[str] = Field(
        default_factory=list,
        description="Up to 12 technologies/tools mentioned only in a skills list or touched lightly, lowercase.",
    )
    suggested_roles: list[RoleCategory] = Field(description="1-3 role categories their actual career work fits best")
    primary_track: Optional[TrackKey] = Field(
        default=None,
        description="For tech people: their SINGLE main engineering discipline based on their actual job titles and "
                    "experience bullets — frontend vs backend vs fullstack vs mobile vs ai vs devops vs qa vs etc. "
                    "A frontend engineer who lists Node.js in their skills is still 'frontend'. Only pick 'fullstack' "
                    "if their actual work spans both frontend UI and backend servers/databases. Null for non-tech.",
    )
    tracks: list[TrackKey] = Field(
        default_factory=list,
        description="Only for tech people: the kinds of work their actual jobs/projects so far have been, 1-3. "
                    "Distinguish frontend, backend, and fullstack from actual experience — NEVER add 'backend' just "
                    "because 'Node.js' or 'SQL' appears in a skills list, and NEVER add 'qa' for mentioning testing.")
    domains: list[DomainKey] = Field(
        default_factory=list,
        description="0-4 industry or business domains this person has actually worked in across their jobs/projects.",
    )
    work_themes: list[WorkThemeKey] = Field(
        default_factory=list,
        description="1-6 concrete kinds of work they have actually done across their career/projects.",
    )
    proof_points: list[ProofPoint] = Field(
        default_factory=list,
        description="3 to 6 concrete projects or work achievements with what they built, tools used, and real "
                    "numbers/outcomes from the resume. Never invent anything.",
    )
    summary: str = Field(default="", description="Three sentences in third person: background, strongest work, what they want")

    @field_validator("proof_points", mode="before")
    @classmethod
    def _norm_proof_points(cls, v):
        return [] if v is None else v

    @field_validator("suggested_roles", mode="before")
    @classmethod
    def _norm_suggested_roles(cls, v):
        return _filter_allowed(v, _ROLE_SET)

    @field_validator("primary_track", mode="before")
    @classmethod
    def _norm_primary_track(cls, v):
        if not isinstance(v, str):
            return None
        k = v.strip().lower().replace("-", "_").replace(" ", "_")
        return k if k in _TRACK_SET else None

    @field_validator("tracks", mode="before")
    @classmethod
    def _norm_r_tracks(cls, v):
        return _filter_allowed(v, _TRACK_SET)

    @field_validator("domains", mode="before")
    @classmethod
    def _norm_r_domains(cls, v):
        return _filter_allowed(v, _DOMAIN_SET)

    @field_validator("work_themes", mode="before")
    @classmethod
    def _norm_r_themes(cls, v):
        return _filter_allowed(v, _THEME_SET)


_RESUME_SYSTEM = (
    "You turn a job seeker's resume into a structured career profile. Report only what is written. "
    "Study their actual job titles, work experience bullets, and projects — NOT just the skills keyword list. "
    "Accurately distinguish frontend vs backend vs fullstack based on what they actually built and owned, "
    "separate core technologies proven in their work from secondary listed skills, and identify the business "
    "domains and concrete kinds of work they delivered throughout their career."
)


def parse_resume(resume_text: str) -> Optional[ResumeProfile]:
    if not get_settings().ai_enabled or not resume_text.strip():
        return None
    return _parse(
        ResumeProfile,
        _RESUME_SYSTEM,
        resume_text[:20000],
    )


class ResumeFix(BaseModel):
    issue: str = Field(description="What is wrong, in under 12 words, quoting the resume where useful")
    how: str = Field(description="Exactly what to change, one or two sentences, specific to this resume")


class ResumeReview(BaseModel):
    score: int = Field(description="0-100: how likely this resume gets a reply for the roles they want, at their level, in India")
    verdict: str = Field(description="One sentence summary of the resume's biggest strength and biggest gap")
    strengths: list[str] = Field(description="Up to 3 specific things that work, each under 15 words")
    fixes: list[ResumeFix] = Field(description="3 to 6 fixes, most impactful first")


def review_resume(resume_text: str, roles: list[str] | None = None) -> dict:
    """Score a student's resume and list concrete fixes. Uses the model when it is
    configured and falls back to rule-based checks, so every student gets a review."""
    text = (resume_text or "").strip()
    if not text:
        return {}
    if get_settings().ai_enabled:
        try:
            r = _parse(
                ResumeReview,
                "You review resumes of job seekers in India, from students to experienced professionals. Judge each one "
                "against what recruiters expect at that person's level: projects and internships for a fresher, scope, "
                "impact and leadership for someone with years of work. Be specific and honest: quote their own lines, "
                "never invent experience, never give generic advice like 'tailor your resume'. Score strictly: 50 is "
                "an average resume for their level, 80+ is rare.",
                f"Roles they want: {', '.join(roles or []) or 'not stated'}\n\nResume:\n{text[:20000]}",
                writer=True,
            )
            return {"score": max(0, min(100, r.score)), "verdict": r.verdict, "strengths": r.strengths[:3],
                    "fixes": [f.model_dump() for f in r.fixes[:6]], "source": "ai"}
        except Exception:  # noqa: BLE001 - fall back to the rule-based review
            log.exception("resume review failed; using rule-based review")
    return rule_review(text)


_ACTION_VERBS = ("built", "led", "designed", "created", "launched", "improved", "reduced", "increased", "analysed",
                 "analyzed", "developed", "automated", "managed", "organised", "organized", "wrote", "shipped", "won")


def rule_review(text: str) -> dict:
    """Checks that hold for almost every fresher resume, scored out of 100."""
    low = text.lower()
    words = len(text.split())
    checks: list[tuple[bool, int, str, str, str]] = [
        # (passed, points, strength if passed, issue if failed, how to fix)
        (bool(re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)), 10, "Email is easy to find",
         "No email address found", "Put your email at the top, next to your name and phone number."),
        (bool(re.search(r"(\+91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}", text)), 5, "Phone number is listed",
         "No phone number found", "Add a 10-digit mobile number so recruiters can call you for a quick screen."),
        (any(k in low for k in ("linkedin.com", "github.com", "behance", "portfolio", "kaggle", "medium.com")), 10,
         "Links to your work are included", "No LinkedIn, GitHub or portfolio link",
         "Add one link where someone can see your work: GitHub for tech, a portfolio for design, LinkedIn otherwise."),
        (len(re.findall(r"\d+(\.\d+)?\s?(%|x\b|k\b|lakh|users|students|hours|minutes|days|₹|rs)", low)) >= 2, 20,
         "Results are shown with numbers", "Few results backed by numbers",
         "Rewrite your top 3 bullets to end in a number: how many users, how much faster, what percentage changed."),
        (sum(low.count(v) for v in _ACTION_VERBS) >= 4, 15, "Bullets start with what you did",
         "Bullets describe duties, not what you did", "Start each bullet with a verb like built, led or reduced, then the result."),
        ("project" in low, 15, "Has a projects section", "No projects section",
         "Add 2 projects with what you built, the tools you used and one result. For freshers this matters most."),
        (any(k in low for k in ("skills", "tools", "technologies")), 10, "Skills are listed",
         "No skills section", "Add a short skills line with the tools named in the jobs you want."),
        (200 <= words <= 750, 15, "Length fits one page", "Too short" if words < 200 else "Too long for a fresher",
         "Aim for one page: 300 to 600 words." if words < 200 else "Cut it to one page: keep your best 2 projects and drop school-level details."),
    ]
    score = sum(pts for ok, pts, *_ in checks if ok)
    strengths = [s for ok, _, s, _, _ in checks if ok][:3]
    fixes = [{"issue": issue, "how": how} for ok, pts, _, issue, how in sorted(checks, key=lambda c: -c[1]) if not ok][:6]
    verdict = ("Solid basics. The fixes below are what still stands between you and more replies." if score >= 70
               else "A few changes below will make recruiters far more likely to reply.")
    return {"score": score, "verdict": verdict, "strengths": strengths, "fixes": fixes, "source": "rules"}


# ---------------------------------------------------------------- writing

class Email(BaseModel):
    subject: str
    body: str


_WRITER_SYSTEM = (
    "You write short direct cold emails for job seekers sent from their own Gmail to a founder, "
    "hiring manager, or recruiter. Sound like a real sharp person texting a peer at work: more than "
    "casual and less than professional. Zero AI slop. Never use phrases like I hope this finds you well, "
    "I am writing to express my interest, I wanted to reach out, thrilled, excited, passionate, leverage, "
    "synergy, robust, delve, seamlessly, cutting edge, game changing, fast paced, deeply, genuinely, "
    "incredibly, truly, uniquely, would love the opportunity, open to a quick 10 min chat, quick chat, "
    "coffee chat, hop on a call, pick your brain, looking forward to hearing from you, reach out, or "
    "hit the ground running. Structural unslop rules: never use negative parallelisms like not just X "
    "but Y or not only X but also Y or more than just. Never pad sentences with rule of three lists "
    "or rhetorical questions or throat clearing intros like As a passionate or With my background in. "
    "Write a true hybrid of what the company wants and what the candidate actually did: "
    "1) Read the job post and verified company facts to understand what the company or team builds, "
    "its domain, and the specific technical or product problem this role is hired to solve. Open by "
    "connecting directly to that product, domain, or requirement instead of a generic Saw you are hiring line. "
    "If the poster is a recruiting or staffing agency (for example HR or staffing firm), write naturally "
    "to the recruiter about the role requirements without pretending the agency builds the product. "
    "2) Bridge the top 1 or 2 requirements from the job description to the SPECIFIC matching work from "
    "the resume (pick the resume experience that actually matches this job stack or domain, even if "
    "another unrelated project has bigger numbers) and make clear why it fits what they need. "
    "3) Only mention company funding, investors, YC batch, or product facts if explicitly provided in "
    "the prompt or job post: never guess or invent company details, experience numbers, or links. "
    "Say nothing about the candidate that the resume does not say: no start date, notice period, availability, "
    "willingness to relocate or years of experience unless it is written there. "
    "End plainly like a normal person such as Attached my resume below. Let me know if you are still "
    "looking and want to talk. Put one concrete thought in each short sentence using direct active verbs. "
    "Strict format rules: plain text only, never use Markdown (no bold, italics, headings, bullets, or "
    "markdown links). Strict punctuation rule: do not use any commas, apostrophes, semicolons, em dashes, "
    "or exclamation marks anywhere in the subject or body. Write short clean sentences using only periods "
    "question marks and line breaks. Expand contractions like I am and do not instead of using apostrophes. "
    "Keep it tight and under 105 words. Sign with just the senders first name."
)

_CONTRACTIONS = (
    (r"\bI['’]m\b", "I am"), (r"\bI['’]ve\b", "I have"), (r"\bI['’]d\b", "I would"),
    (r"\bI['’]ll\b", "I will"), (r"\byou['’]re\b", "you are"), (r"\byou['’]ve\b", "you have"),
    (r"\byou['’]d\b", "you would"), (r"\byou['’]ll\b", "you will"), (r"\bwe['’]re\b", "we are"),
    (r"\bwe['’]ve\b", "we have"), (r"\bwe['’]ll\b", "we will"), (r"\bthey['’]re\b", "they are"),
    (r"\bit['’]s\b", "it is"), (r"\bthat['’]s\b", "that is"), (r"\bthere['’]s\b", "there is"),
    (r"\bhere['’]s\b", "here is"), (r"\blet['’]s\b", "let us"), (r"\bdon['’]t\b", "do not"),
    (r"\bdoesn['’]t\b", "does not"), (r"\bdidn['’]t\b", "did not"), (r"\bcan['’]t\b", "cannot"),
    (r"\bwon['’]t\b", "will not"), (r"\bwouldn['’]t\b", "would not"), (r"\bcouldn['’]t\b", "could not"),
    (r"\bshouldn['’]t\b", "should not"), (r"\bisn['’]t\b", "is not"), (r"\baren['’]t\b", "are not"),
    (r"\bwasn['’]t\b", "was not"), (r"\bweren['’]t\b", "were not"), (r"\bhaven['’]t\b", "have not"),
    (r"\bhasn['’]t\b", "has not"), (r"\bhadn['’]t\b", "had not"),
)

_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_MD_BOLD_ITALIC = re.compile(r"(\*\*|__|\*)([^\n*]+?)\1")
_MD_HEADING = re.compile(r"^\s*#{1,6}\s+", re.M)
_MD_BULLET = re.compile(r"^\s*(?:[-*•●▪]+|\d+[.)])\s+", re.M)


def clean_human_text(text: str) -> str:
    """Enforce plain-text unslop style: strip Markdown, expand contractions, no , ; ' — !."""
    out = text or ""
    out = _MD_LINK.sub(r"\1", out)
    out = _MD_HEADING.sub("", out)
    out = _MD_BULLET.sub("", out)
    for _ in range(2):
        out = _MD_BOLD_ITALIC.sub(r"\2", out)
    for pat, rep in _CONTRACTIONS:
        def _match_case(m, r=rep):
            s = m.group(0)
            return r[0].upper() + r[1:] if s and s[0].isupper() else r
        out = re.sub(pat, _match_case, out, flags=re.I)
    out = out.replace("—", " ").replace("–", " ")
    out = re.sub(r"[,;'’`!]", "", out)
    lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in out.splitlines()]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _clean_email(email: Email) -> Email:
    return Email(subject=clean_human_text(email.subject), body=clean_human_text(email.body))


def _format_company_context(brief: Optional[dict]) -> str:
    """Compact, strictly source-grounded company context block for outbound writers."""
    if not brief or not isinstance(brief, dict):
        return ""
    lines: list[str] = []
    if brief.get("product"):
        lines.append(f"What they build: {brief['product']}")
    if brief.get("yc_batch"):
        lines.append(f"YC batch: {brief['yc_batch']}")
    funding_bits = [b for b in (brief.get("funding_stage"), brief.get("funding_amount"), brief.get("funding_date")) if b]
    if funding_bits and brief.get("source_url"):
        inv = ", ".join(brief.get("investors") or [])
        line = "Funding: " + " · ".join(funding_bits) + (f" (backed by {inv})" if inv else "")
        lines.append(line)
    if brief.get("tech_stack"):
        lines.append("Tech stack: " + ", ".join((brief.get("tech_stack") or [])[:8]))
    if not lines:
        return ""
    return (
        "Verified company facts (only mention what is listed here; never guess or add details):\n"
        + "\n".join(lines)
        + "\n\n"
    )


def _select_matched_proofs(student: dict, job: dict, brief: Optional[dict]) -> list[dict]:
    from sonar import career

    cp = student.get("career_profile") or {}
    return career.select_proof_points(
        cp.get("proof_points") or student.get("proof_points") or [],
        student.get("resume_text") or "",
        job,
        company_brief=brief,
        limit=2,
    )


def _extract_proof_line(resume_text: str) -> str:
    """Pull one concrete highlight (built/shipped/numbers) from resume text for the fallback email."""
    raw = (resume_text or "").strip()
    if not raw:
        return ""
    candidates: list[tuple[int, str]] = []
    for chunk in re.split(r"[\n•●▪]+", raw):
        line = re.sub(r"^[\s\-*>0-9.)]+", "", chunk).strip()
        if not (25 <= len(line) <= 150):
            continue
        low = line.lower()
        if any(skip in low for skip in ("@", "http", "linkedin.com", "github.com", "cgpa", "gpa", "b.tech", "university", "college", "education")):
            continue
        score = 0
        if re.search(r"\b(built|shipped|created|launched|developed|scaled|reduced|increased|designed|led|automated|deployed|engineered)\b", low):
            score += 3
        if re.search(r"\d+(\.\d+)?\s*(%|x\b|k\b|m\b|users|requests|ms|days|hours|lakh|customers|clients|downloads)", low):
            score += 3
        if score:
            candidates.append((score, line))
    if not candidates:
        return ""
    best = max(candidates, key=lambda x: x[0])[1]
    best = clean_human_text(best).rstrip(".")
    if len(best) > 125:
        best = best[:125].rsplit(" ", 1)[0]
    return best + "."


def write_application(
    student: dict,
    job: dict,
    company_brief: Optional[dict] = None,
    *,
    fast: bool = False,
) -> Email:
    brief = company_brief or job.get("company_brief")
    # No resume: the AI has nothing true to say about the person and would invent a background.
    if not get_settings().ai_enabled or not (student.get("resume_text") or "").strip():
        return _template_application(student, job, brief)
    proofs = _select_matched_proofs(student, job, brief)
    proof_block = ""
    if proofs:
        proof_lines = [
            f"- {p['title']}: {p['summary']}" if p.get("title") else f"- {p['summary']}"
            for p in proofs
        ]
        proof_block = (
            "Most relevant projects/achievements from this candidate for this role (anchor the email on the best one):\n"
            + "\n".join(proof_lines)
            + "\n\n"
        )
    company_block = _format_company_context(brief)
    job_skills = [str(x).strip() for x in (job.get("skills") or []) if str(x).strip()][:10]
    job_summary = (job.get("summary") or "").strip()
    role_meta = ""
    if job_summary:
        role_meta += f"Role summary: {job_summary}\n"
    if job_skills:
        role_meta += f"Key skills in post: {' '.join(job_skills)}\n"
    user = (
        f"Write a short tailored email to the person who posted this opening.\n\n"
        f"Role: {job['title']} at {job['company'] or 'their company'}\n"
        f"Poster: {job.get('poster_name') or 'the hiring team'}\n"
        f"{role_meta}"
        f"Job post:\n{job['raw_text'][:2800]}\n\n"
        f"{company_block}"
        f"Candidate: {student['name']}\n"
        f"{proof_block}"
        f"Resume excerpt:\n{student['resume_text'][:4000]}\n\n"
        "Use the job post and verified company facts to understand what the company or role actually needs. "
        "Connect the candidates most relevant work from the resume directly to those requirements rather than "
        "just reciting an unrelated project. Say the resume is attached. Plain text only. Zero markdown. "
        "Zero commas. Zero apostrophes. Zero AI cliches."
    )
    try:
        return _clean_email(_parse(Email, _WRITER_SYSTEM, user, writer=not fast))
    except Exception:
        from sonar.queue import final_attempt

        if _remaining() is None and not final_attempt():
            raise  # a background task with retries left: try the AI again later
        # A web request, or the last try of a background task: a plain email beats no email.
        log.warning("application writer unavailable; using the template", exc_info=True)
        return _template_application(student, job, brief)


class ReferrerCheck(BaseModel):
    works_at_company: bool = Field(description="The poster says they work at the company now (not just sharing its jobs)")
    offers_referrals: bool = Field(description="The poster offers to refer people there. False if they say they can't refer, "
                                               "ask for a referral themselves, or only list openings")
    role: str = Field(description="Their job at the company in a few words, e.g. 'Software engineer at Rubrik'; '' if unknown")
    quote: str = Field(description="Under 25 words copied from the post that show the referral offer; '' if none")


_REFERRER_SYSTEM = (
    "You check LinkedIn posts for a job seeker who wants a referral. Only say yes when the post itself "
    "shows the poster works at the named company and offers to refer people there. Recruiters, "
    "job-list curators, career coaches and people looking for jobs are not referrers. Never guess."
)


def check_referrer(company: str, poster_name: str, text: str) -> Optional[ReferrerCheck]:
    """None when the AI isn't available (the caller falls back to strict keyword rules)."""
    if not get_settings().ai_enabled:
        return None
    try:
        return _parse(ReferrerCheck, _REFERRER_SYSTEM,
                      f"Company: {company}\nPoster: {poster_name}\n\nPost:\n{text[:4000]}")
    except Exception:
        log.warning("referrer check unavailable; using keyword rules", exc_info=True)
        return None


def write_referral_ask(
    student: dict,
    job: dict,
    referrer: dict,
    by_email: bool = True,
    company_brief: Optional[dict] = None,
) -> Email:
    brief = company_brief or job.get("company_brief")
    if not get_settings().ai_enabled or not has_resume(student):  # no resume: the AI would invent a background
        return _template_referral(student, job, referrer, by_email, brief)
    said = referrer.get("evidence", "")
    proofs = _select_matched_proofs(student, job, brief)
    proof_block = ""
    if proofs:
        proof_block = (
            "Most relevant work from this candidate:\n"
            + "\n".join(f"- {p['summary']}" for p in proofs)
            + "\n\n"
        )
    company_block = _format_company_context(brief)
    user = (
        f"Write a referral request to {referrer['name']}"
        + (f" ({referrer['headline']})" if referrer.get("headline") else "")
        + f" who works at {job['company']}.\n"
        + (f'In a LinkedIn post they wrote: "{said}"\n' if said else "")
        + f"Role: {job['title']} at {job['company']} {job.get('post_url', '')}\n\n"
        f"{company_block}"
        f"Job seeker: {student['name']}\n"
        f"{proof_block}"
        f"Resume excerpt:\n{student['resume_text'][:4000]}\n\n"
        "Only mention their post if the quote above is given and say nothing about it beyond the quote. "
        "If the role reads like a category like Software role rather than a real title refer to it as "
        "an open role at the company instead of inventing a title. Keep it easy to say yes to. "
        + ("Say the resume is attached." if by_email else
           "This goes as a LinkedIn message under 80 words no subject line needed no resume attached "
           "so offer to share the resume instead.")
    )
    try:
        return _clean_email(_parse(Email, _WRITER_SYSTEM, user, writer=True))
    except Exception:
        if _remaining() is None:
            raise
        log.warning("referral writer unavailable; using the template", exc_info=True)
        return _template_referral(student, job, referrer, by_email, brief)


def write_followup(student: dict, job: dict, original_body: str, n: int) -> str:
    if not get_settings().ai_enabled:
        sender = clean_human_text(_first(student["name"]))
        title = clean_human_text(job.get("title") or "the open role")
        return clean_human_text(
            f"Hey\n\nBumping this up in case it got buried. Still keen on the {title} role "
            f"and happy to share anything else that helps.\n\n{sender}"
        )
    user = (
        f"Write follow-up #{n} (2-3 short sentences) to this application that got no reply.\n\n"
        f"Original email:\n{original_body}\n\nRole: {job['title']} at {job['company']}"
    )
    return clean_human_text(_parse(Email, _WRITER_SYSTEM, user, writer=True).body)


class TailoredResume(BaseModel):
    headline: str = Field(description="One-line resume headline for this role, using only words and skills from the resume, never the job's")
    bullets: list[str] = Field(description="All the resume's work and project bullets, up to 7, rewritten, most relevant to the role first, all true to the resume")
    missing_skills: list[str] = Field(description="Skills the post asks for that the resume does not show")


# Not the cold-email voice (_WRITER_SYSTEM): that one bans commas, which turned 12,000 into 12000.
_TAILOR_SYSTEM = (
    "You edit resumes. You reorder and reword a person's own resume bullets so the ones that matter most "
    "for one job come first. Every fact comes from the resume: never add a task, tool, skill, employer, "
    "number or result that is not written there, even if the job asks for it. Never add a purpose, benefit "
    "or outcome the resume does not state, like 'to support brand goals' or 'driving engagement'. "
    "Results are the most valuable part. When a bullet has a number, amount, percentage or before-and-after "
    "result, keep all of it, written exactly as in the resume (Rs 1.5 lakh, 12,000, 31%). Never shorten a "
    "bullet by dropping its result. Return every work and project bullet, up to 7: ones that matter less for "
    "this job go last, they are not left out or cut down. Start each bullet with a plain past-tense verb. One sentence each, "
    "normal punctuation, no markdown, no buzzwords."
)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUMBER.findall(text or "")}


def _mentions(text: str, skill: str) -> bool:
    """True when every word of the skill is in the text ('Excel reporting' in 'reporting in MS Excel')."""
    words = re.findall(r"[a-z0-9+#&.]+", skill.lower().replace("/", " "))
    return bool(words) and all(re.search(rf"(?<![a-z0-9]){re.escape(w.rstrip('.'))}", text.lower()) for w in words)


# Words a headline may use that say nothing about what the person has done.
_PLAIN = {"and", "the", "with", "for", "from", "who", "has", "have", "can", "experience", "experienced", "skilled",
          "skills", "professional", "background", "expertise", "specialist", "specializing", "specialising", "focused",
          "proficient", "across", "using", "years", "candidate", "graduate", "person", "work", "working", "hands-on",
          "each", "every", "over", "into", "than", "that", "this", "their", "while", "which", "about", "through",
          "three", "four", "five", "seven", "eight", "nine", "weekly", "monthly", "daily",
          "managed", "achieving", "achieved", "reducing", "reduced", "reduction", "resulting", "reaching", "growing"}


def _all_from(resume: str, headline: str) -> bool:
    """True when every meaningful word of the headline is in the resume, in some form (market/marketing)."""
    have = {w[:5] for w in re.findall(r"[a-z0-9+#]+", resume.lower())}
    words = [w for w in re.findall(r"[a-z0-9+#-]+", headline.lower()) if len(w) > 2 and w not in _PLAIN]
    return all(p[:5] in have for w in words for p in w.split("-") if len(p) > 2 and p not in _PLAIN)


MAX_NEW_WORDS = 2  # rewording a bullet swaps a verb or two; more than this is new content


def _new_words(resume: str, line: str) -> int:
    have = {w[:5] for w in re.findall(r"[a-z]+", resume.lower())}
    return len({w[:5] for w in re.findall(r"[a-z]+", line.lower()) if len(w) > 3 and w not in _PLAIN} - have)


def _claims_ok(resume: str, line: str, missing: list[str]) -> bool:
    """False when a line claims a figure or skill the resume doesn't have, or pads it with things the
    person never said ("expanding brand reach and engagement")."""
    if _new_words(resume, line) > MAX_NEW_WORDS:
        return False
    from sonar.career import _extract_skills_in

    skills = set(_extract_skills_in(line)) - set(_extract_skills_in(resume))
    claimed = [k for k in [*skills, *missing] if _mentions(line, k) and not _mentions(resume, k)]
    return _numbers(line) <= _numbers(resume) and not claimed


def has_resume(student: dict) -> bool:
    return bool((student.get("resume_text") or "").strip())


def tailor_resume(student: dict, job: dict) -> Optional[TailoredResume]:
    """The person's resume bullets, reworded for this job. None without a resume (the AI would invent
    a background) or when no model answered."""
    if not get_settings().ai_enabled or not has_resume(student):
        return None
    resume = student["resume_text"][:8000]
    user = f"Job post:\n{job['raw_text'][:3000]}\n\nResume:\n{resume}\n\nRewrite the resume bullets for this job."
    try:
        # The fast model: the slower writer timed out or was busy on every real visit (Dec 2026), costing 6 seconds.
        tr = _parse(TailoredResume, _TAILOR_SYSTEM, user)
    except Exception:
        if _remaining() is None:
            raise
        log.warning("resume tailor unavailable", exc_info=True)
        return None
    # Instructions alone didn't hold: a test headline claimed the MS Excel the job wanted.
    tr.bullets = [b.strip() for b in tr.bullets if b.strip() and _claims_ok(resume, b, tr.missing_skills)]
    if not (_all_from(resume, tr.headline) and _claims_ok(resume, tr.headline, tr.missing_skills)):
        tr.headline = ""
    # The page says "the post also asks for": only what the post really says and the resume doesn't.
    post = f"{job.get('title') or ''} {job['raw_text']}"
    tr.missing_skills = [k for k in tr.missing_skills if _mentions(post, k) and not _mentions(resume, k)][:8]
    if not tr.bullets:
        log.warning("resume tailor: nothing true to the resume came back")
        return None
    return tr


# ---------------------------------------------------------------- templates (no-AI fallback)

def _first(name: str) -> str:
    return (name or "").strip().split(" ")[0] or "there"


def _template_company_hook(company: str, title: str, brief: Optional[dict]) -> str:
    if brief and brief.get("funding_amount") and brief.get("source_url"):
        amt = clean_human_text(str(brief["funding_amount"]))
        stage = clean_human_text(str(brief.get("funding_stage") or ""))
        if stage:
            return f"Saw {company} raised {amt} {stage} and is hiring for {title}."
        return f"Saw {company} raised {amt} and is hiring for {title}."
    if brief and brief.get("yc_batch"):
        batch = clean_human_text(str(brief["yc_batch"]))
        return f"Saw {company} (YC {batch}) is hiring for {title}."
    if brief and brief.get("product"):
        prod = clean_human_text(str(brief["product"])).rstrip(".")
        if len(prod) > 90:
            prod = prod[:90].rsplit(" ", 1)[0]
        if prod:
            return f"Saw {company} is building {prod} and hiring for {title}."
    return f"Saw you are hiring for {title} at {company}."


def _template_application(student: dict, job: dict, company_brief: Optional[dict] = None) -> Email:
    brief = company_brief or job.get("company_brief")
    has_resume = bool((student.get("resume_text") or "").strip())
    company = clean_human_text(job.get("company") or "your team")
    title = clean_human_text(job.get("title") or "the open role")
    poster = clean_human_text(_first(job.get("poster_name", ""))) if job.get("poster_name") else ""
    greeting = f"Hey {poster}" if poster and poster.lower() != "there" else "Hey"
    job_blob = f"{job.get('title') or ''} {job.get('summary') or ''} {(job.get('raw_text') or '')[:1500]} {' '.join(job.get('skills') or [])}".lower()
    raw_skills = [clean_human_text(x) for x in (student.get("skills") or []) if clean_human_text(x)]
    matched_skills = [sk for sk in raw_skills if sk.lower() in job_blob][:3]
    skills = matched_skills or raw_skills[:3]
    matched = _select_matched_proofs(student, job, brief)
    proof = ""
    if matched:
        raw_p = clean_human_text(matched[0].get("summary") or "").rstrip(".")
        if len(raw_p) > 135:
            raw_p = raw_p[:135].rsplit(" ", 1)[0]
        if raw_p:
            proof = raw_p + "."
    if not proof:
        proof = _extract_proof_line(student.get("resume_text", ""))
    opener = _template_company_hook(company, title, brief)
    bridge = ""
    if matched_skills:
        sk_str = " and ".join(matched_skills) if len(matched_skills) <= 2 else f"{matched_skills[0]} {matched_skills[1]} and {matched_skills[2]}"
        bridge = f" My work with {sk_str} lines up closely with what you are looking for."
    if proof:
        pitch = f"{opener}{bridge} {proof}"
    elif skills:
        skill_str = " and ".join(skills) if len(skills) <= 2 else f"{skills[0]} {skills[1]} and {skills[2]}"
        pitch = f"{opener} I work hands on with {skill_str} and ship fast."
    elif has_resume:
        pitch = f"{opener} My background lines up with what you described and my resume has the details."
    else:
        pitch = f"{opener} I would love to be considered for it."
    sender = clean_human_text(_first(student.get("name", "")))
    signoff = sender if sender and sender.lower() != "there" else "Best"
    close = ("Attached my resume below." if has_resume
             else "Happy to send my resume right away.")
    body = (
        f"{greeting}\n\n"
        f"{pitch}\n\n"
        f"{close} Let me know if you are still looking and want to talk\n\n"
        f"{signoff}"
    )
    return _clean_email(Email(subject=f"{title} at {company}", body=body))


def _template_referral(
    student: dict,
    job: dict,
    referrer: dict,
    by_email: bool = True,
    company_brief: Optional[dict] = None,
) -> Email:
    brief = company_brief or job.get("company_brief")
    ref_first = clean_human_text(_first(referrer.get("name", "")))
    greeting = f"Hey {ref_first}" if ref_first and ref_first.lower() != "there" else "Hey"
    company = clean_human_text(job.get("company") or "your team")
    title = clean_human_text(job.get("title") or "the open role")
    matched = _select_matched_proofs(student, job, brief)
    proof = ""
    if matched:
        raw_p = clean_human_text(matched[0].get("summary") or "").rstrip(".")
        if len(raw_p) > 125:
            raw_p = raw_p[:125].rsplit(" ", 1)[0]
        if raw_p:
            proof = f" {raw_p}."
    resume = ("Attached my resume below." if by_email and has_resume(student)
              else "Happy to share my resume here if it looks like a fit.")
    sender = clean_human_text(_first(student["name"]))
    body = (
        f"{greeting}\n\n"
        f"Saw your post about referrals at {company}. Applying for {title}.{proof}\n\n"
        f"Would you be open to referring me? {resume}\n\n"
        f"{sender}"
    )
    return _clean_email(Email(subject=f"Referral for {title} at {company}", body=body))


class FundingIntel(BaseModel):
    is_funding_news: bool = Field(description="True only if an article reports this company raised venture funding, a grant, or joined YC")
    funding_stage: str = Field(default="", description="Short stage e.g. Pre-Seed, Seed, Series A, Series B, YC. Empty if not stated.")
    funding_amount: str = Field(default="", description="Exact amount as reported e.g. $5M or ₹25 Cr. Empty if not stated.")
    funding_date: str = Field(default="", description="Month and year e.g. Oct 2026 or 2026. Empty if not stated.")
    investors: list[str] = Field(default_factory=list, description="Up to 4 investor names explicitly named in the article")
    product: str = Field(default="", description="One plain sentence of what the company builds, only if stated in the article")
    source_url: str = Field(default="", description="The EXACT article URL from the input that supports this funding claim. Never invent a URL.")


def extract_funding_news(company: str, articles: list[dict]) -> Optional[FundingIntel]:
    """Extract strictly source-grounded funding details from news items, or None if AI is off."""
    if not get_settings().ai_enabled or not articles:
        return None
    allowed_urls = {a.get("url", "").strip() for a in articles if a.get("url")}
    lines = [
        f"[{i + 1}] Title: {a.get('title', '')}\nDate: {a.get('date', '')}\nURL: {a.get('url', '')}\nSnippet: {a.get('snippet', '')[:300]}"
        for i, a in enumerate(articles[:6])
    ]
    system = (
        "You verify startup funding news. Report ONLY facts explicitly stated in the provided articles "
        "about the named company. Never guess funding amounts, stages, or investors. The source_url "
        "MUST be copied verbatim from one of the input article URLs."
    )
    user = f"Company: {company}\n\nArticles:\n" + "\n\n".join(lines)
    try:
        res = _parse(FundingIntel, system, user, background=True)
    except Exception:
        log.debug("extract_funding_news failed for %s", company, exc_info=True)
        return None
    if res and res.is_funding_news and res.source_url in allowed_urls:
        return res
    return None


def normalise_company(name: str) -> str:
    n = (name or "").lower()
    n = re.sub(r"\b(pvt|private|ltd|limited|inc|llp|technologies|technology|labs|india)\b\.?", "", n)
    return re.sub(r"[^a-z0-9]+", "", n)


# ---------------------------------------------------------------- AI recruiting (company side)

class RubricItem(BaseModel):
    name: str = Field(description="Short criterion name, e.g. 'Structured thinking'")
    good: str = Field(description="One sentence: what a strong answer shows")


class WorkTask(BaseModel):
    title: str
    prompt: str = Field(description="The task as given to the candidate: real day-one work, doable in 30-60 minutes, "
                                    "answered in text or a link")
    look_for: str = Field(description="What a strong submission includes")


class RoleProfile(BaseModel):
    title: str
    role_category: RoleCategory
    job_type: Literal["internship", "full_time"]
    cities: list[str]
    remote: bool
    skills: list[str] = Field(description="Up to 10 concrete skills, lowercase")
    must_haves: list[str] = Field(description="3-5 things a hire must show; skills or behaviours, not degrees")
    nice_to_haves: list[str] = Field(description="Up to 4")
    questions: list[str] = Field(description="Exactly 5 interview questions at the level the role needs, each answerable "
                                             "in writing in 3-5 minutes, testing the must-haves with real examples")
    rubric: list[RubricItem] = Field(description="Exactly 4 criteria used to score every candidate the same way")
    task: WorkTask


_RECRUITER_SYSTEM = (
    "You are a recruiter for hiring in India. Companies describe a role the way they would to a "
    "colleague; you work out what actually matters. Candidates range from fresh graduates to experienced "
    "people, so judge real examples at the level the role needs, not college brand. Be specific to this role."
)


def role_profile(brief: str, company: str = "") -> RoleProfile:
    if not get_settings().ai_enabled:
        return _template_profile(brief)
    user = f"Company: {company}\n\nThe company's brief:\n{brief[:6000]}"
    return _parse(RoleProfile, _RECRUITER_SYSTEM, user, writer=True)


class CriterionScore(BaseModel):
    name: str
    score: int = Field(description="1 (no evidence) to 5 (excellent, specific evidence)")
    evidence: str = Field(description="One sentence quoting or pointing to the answer")


class InterviewGrade(BaseModel):
    criteria: list[CriterionScore]
    overall: int = Field(description="0-100, consistent with the criteria scores")
    summary: str = Field(description="Three sentences for the hiring manager")
    strengths: list[str] = Field(description="Up to 3")
    improve: list[str] = Field(description="Up to 3 kind, specific things the candidate could do better")
    red_flags: list[str] = Field(description="E.g. answers that ignore the question, look copied or AI-generated, "
                                             "or contradict each other. Empty if none.")


def grade_interview(profile: dict, answers: list[dict]) -> Optional[InterviewGrade]:
    if not get_settings().ai_enabled:
        return None
    rubric = "\n".join(f"- {r['name']}: {r['good']}" for r in profile.get("rubric", []))
    qa = "\n\n".join(f"Q{i + 1}: {a['q']}\nA{i + 1} ({a.get('secs', 0)}s{', pasted' if a.get('pasted') else ''}): "
                     f"{a['a'][:3000]}" for i, a in enumerate(answers))
    user = (f"Role: {profile.get('title', '')}\nMust-haves: {', '.join(profile.get('must_haves', []))}\n\n"
            f"Score every candidate on exactly these criteria:\n{rubric}\n\nInterview:\n{qa}")
    return _parse(InterviewGrade, _RECRUITER_SYSTEM + " Score strictly and the same way for everyone.", user)


class TaskGrade(BaseModel):
    score: int = Field(description="0-100")
    summary: str = Field(description="Two sentences for the hiring manager")
    strengths: list[str]
    improve: list[str]


def grade_task(profile: dict, answer: str) -> Optional[TaskGrade]:
    if not get_settings().ai_enabled:
        return None
    task = profile.get("task", {})
    user = (f"Role: {profile.get('title', '')}\nTask: {task.get('prompt', '')}\n"
            f"A strong submission: {task.get('look_for', '')}\n\nSubmission:\n{answer[:12000]}")
    return _parse(TaskGrade, _RECRUITER_SYSTEM + " Grade the work as the hiring manager would.", user)


def write_rejection_feedback(profile: dict, report: dict) -> str:
    """Kind, specific feedback for a candidate who isn't moving forward."""
    good = report.get("strengths") or []
    better = report.get("improve") or []
    lines = [f"Thanks for doing the interview for {profile.get('title', 'the role')}."]
    if good:
        lines.append("What stood out: " + "; ".join(good[:2]) + ".")
    if better:
        lines.append("To get stronger for roles like this: " + "; ".join(better[:3]) + ".")
    return " ".join(lines)


_QUESTIONS_BY_ROLE = {
    "software": "Walk us through something you built. What was the hardest bug and how did you find it?",
    "data": "Tell us about a time you used data to answer a question. What did you find, and what changed because of it?",
    "product": "Pick an app you use every day. What one thing would you change, and how would you know it worked?",
    "design": "Walk us through one design you're proud of: the problem, two options you rejected, and why.",
    "marketing": "Describe something you promoted or wrote that people responded to. What did you try, and what happened?",
    "sales": "Tell us about a time you convinced someone who said no at first. What did you do differently?",
}


def _template_profile(brief: str) -> RoleProfile:
    low = brief.lower()
    role = next((r for r in _QUESTIONS_BY_ROLE if r in low), "other")
    first = re.split(r"[.\n!?]", brief.strip(), maxsplit=1)[0] if brief.strip() else "New role"
    first = re.sub(r"^(we need|we want|we're looking for|we are looking for|looking for|we're hiring|we are hiring|hiring|need|we)\s+((a|an)\s+)?", "", first, flags=re.I)
    first_line = re.split(r"\s+(in|for|who|to|at|with)\s+", first, maxsplit=1)[0].strip()[:80] or "New role"
    first_line = first_line[0].upper() + first_line[1:]
    return RoleProfile(
        title=first_line, role_category=role, job_type="internship" if "intern" in low else "full_time",
        cities=[], remote="remote" in low, skills=[],
        must_haves=["Clear written communication", "Owns work end to end", "Learns fast"],
        nice_to_haves=[],
        questions=[
            _QUESTIONS_BY_ROLE.get(role, "Tell us about the piece of work you're proudest of. What exactly was your part?"),
            "Why this role, and what do you want to learn in your first three months?",
            "Describe a time something went wrong in a project. What did you do next?",
            "Tell us about a time you had to learn something new quickly. How did you go about it?",
            "What would your teammates say you're best at, and what you should work on?",
        ],
        rubric=[RubricItem(name="Relevant evidence", good="Gives concrete examples that match the role"),
                RubricItem(name="Ownership", good="Says what they personally did and what changed because of it"),
                RubricItem(name="Communication", good="Clear, structured, answers the question asked"),
                RubricItem(name="Motivation", good="Specific reasons for this role and company")],
        task=WorkTask(title="A first-week task",
                      prompt="Write a one-page plan for your first two weeks in this role: what you'd learn, "
                             "who you'd talk to, and one small thing you'd ship.",
                      look_for="Specific, realistic steps tied to the role, not generic advice."),
    )

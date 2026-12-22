"""Score how well a job fits a job seeker. Pure function + two SQL entry points.

Matching evaluates the whole career profile read from the resume — NOT just flat technology
keywords or self-selected tags:
  1. Career discipline / specialization (frontend vs backend vs fullstack vs AI/mobile/devops/etc.)
  2. Actual work & responsibilities delivered across their career (work themes + experience overlap)
  3. Industry / business domains worked in (fintech, e-commerce, B2B SaaS, healthtech, etc.)
  4. Technologies used — weighting core skills proven in work/projects above listed-only skills
  5. Logistics & seniority (market, city/remote, job type, years of experience)

The score is deliberately explainable: each component adds a plain reason the job seeker sees.
No model call per pair, so matching a new job against every user is a single query plus arithmetic.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, defer, joinedload

from sonar import career
from sonar import tracks as kinds
from sonar import fields as job_fields
from sonar.fmt import indian_digits
from sonar.markets import CITY_TO_MARKET, effective_markets, is_foreign_regional_remote
from sonar.models import Job, Match, Profile, User
from sonar.queue import enqueue

MATCH_THRESHOLD = 50
NOTIFY_BATCH_DELAY = timedelta(seconds=60)  # gather jobs found close together into one message

_TRACK_SHORT = {
    "frontend": "frontend",
    "backend": "backend",
    "fullstack": "full-stack",
    "mobile": "mobile",
    "ai": "AI/ML",
    "devops": "DevOps/cloud",
    "qa": "QA",
    "security": "security",
    "erp": "ERP/platform",
    "hardware": "embedded/hardware",
    "support": "support/solutions",
    "management": "engineering management",
    "research": "research",
}


@dataclass
class Fit:
    score: int
    reasons: list[str] = field(default_factory=list)
    blocked: Optional[str] = None


_ENTRY_TITLE = re.compile(r"\b(intern|internship|interns|fresher|freshers|trainee|graduate engineer trainee|"
                          r"campus|new grad|entry[- ]level|apprentice)\b", re.I)

# Concrete programming languages, runtimes, frameworks & data platforms.
# When a tech job names concrete stack requirements (e.g. VB6/.NET/C# or PySpark/Hadoop)
# and the candidate's resume has concrete tech skills with ZERO overlap, it's a stack mismatch.
_CONCRETE_STACK_RX: dict[str, re.Pattern] = {
    "python": re.compile(r"\bpython\b", re.I),
    "javascript": re.compile(r"\b(?:javascript|js|ecmascript)\b", re.I),
    "typescript": re.compile(r"\b(?:typescript|ts)\b", re.I),
    "react": re.compile(r"\breact(?:\.?js)?\b(?!\s+native)", re.I),
    "next.js": re.compile(r"\bnext\.?js\b", re.I),
    "vue": re.compile(r"\bvue(?:\.?js)?\b", re.I),
    "angular": re.compile(r"\bangular(?:\.?js)?\b", re.I),
    "svelte": re.compile(r"\bsvelte(?:kit)?\b", re.I),
    "node.js": re.compile(r"\bnode(?:\.?js)?\b", re.I),
    "java": re.compile(r"\bjava\b(?!script)", re.I),
    "spring boot": re.compile(r"\bspring\s?boot\b", re.I),
    "go": re.compile(r"\b(?:golang|go\s+(?:developer|engineer|backend))\b", re.I),
    "rust": re.compile(r"\brust\b", re.I),
    "c#": re.compile(r"(?:^|[\s(/,])c#(?=$|[\s)/,.])|\bcsharp\b", re.I),
    ".net": re.compile(r"(?:^|[\s(/,])\.net(?:\s?core)?\b|\bdotnet\b|\basp\.net\b", re.I),
    "vb6": re.compile(r"\bvb6\b|\bvisual\s+basic\b", re.I),
    "php": re.compile(r"\bphp\b", re.I),
    "laravel": re.compile(r"\blaravel\b", re.I),
    "ruby": re.compile(r"\bruby(?:\s+on\s+rails)?\b|\brails\b", re.I),
    "c++": re.compile(r"(?:^|[\s(/,])c\+\+(?=$|[\s)/,.])|\bcpp\b", re.I),
    "swift": re.compile(r"\bswift\b", re.I),
    "kotlin": re.compile(r"\bkotlin\b", re.I),
    "flutter": re.compile(r"\bflutter\b|\bdart\b", re.I),
    "react native": re.compile(r"\breact\s+native\b", re.I),
    "django": re.compile(r"\bdjango\b", re.I),
    "fastapi": re.compile(r"\bfastapi\b", re.I),
    "flask": re.compile(r"\bflask\b", re.I),
    "pyspark": re.compile(r"\bpyspark\b", re.I),
    "hadoop": re.compile(r"\bhadoop\b", re.I),
    "spark": re.compile(r"\b(?:apache\s+)?spark\b", re.I),
    "databricks": re.compile(r"\bdatabricks\b", re.I),
    "snowflake": re.compile(r"\bsnowflake\b", re.I),
    "airflow": re.compile(r"\bairflow\b", re.I),
    "pytorch": re.compile(r"\bpytorch\b", re.I),
    "tensorflow": re.compile(r"\btensorflow\b", re.I),
    "mlops": re.compile(r"\bmlops\b|\bllmops\b", re.I),
    "power bi": re.compile(r"\bpower\s?bi\b", re.I),
    "tableau": re.compile(r"\btableau\b", re.I),
    "sql": re.compile(r"\b(?:sql|postgresql|postgres|mysql|sql\s+server)\b", re.I),
    "mongodb": re.compile(r"\bmongodb\b|\bmongo\b", re.I),
    "kubernetes": re.compile(r"\bkubernetes\b|\bk8s\b", re.I),
    "terraform": re.compile(r"\bterraform\b", re.I),
    "solidity": re.compile(r"\bsolidity\b", re.I),
}
# JS/TS ecosystem skills overlap closely enough (e.g. a TypeScript/React dev fits a JavaScript/React role).
_STACK_FAMILIES = {
    "javascript": {"javascript", "typescript", "react", "next.js", "vue", "svelte", "node.js"},
    "typescript": {"javascript", "typescript", "react", "next.js", "vue", "svelte", "node.js"},
}
_DATA_SPECIALIST_TITLE = re.compile(
    r"data[\s-]?(?:scientist|engineer)|lead\s*data\s*scientist|\bmlops\b|\bllmops\b|"
    r"\bpyspark\b|\bhadoop\b|\bapache\s?spark\b|\bdatabricks\b|\bstatistical\s+model",
    re.I,
)


# Remote roles that are only open to people in one country. A "worldwide remote" pick should never
# bring in a role that needs US citizenship, a clearance, or living in the UK/EU.
_US_ONLY = re.compile(
    r"\b(?:u\.?s\.?|united states)\s+citizen(?:s|ship)?\b|\bsecurity\s+clearance\b|\b(?:ts/sci|top\s+secret)\b|"
    r"\bgreen\s+card\b|\bauthori[sz]ed\s+to\s+work\s+in\s+the\s+(?:u\.?s\.?|united\s+states)\b|"
    r"\b(?:must|need\s+to|required\s+to)\s+(?:be\s+)?(?:based|located|reside|live)\s+in\s+the\s+(?:u\.?s\.?|united\s+states)\b|"
    r"\b(?:u\.?s\.?|us)[- ]based\s+(?:candidates\s+)?only\b",
    re.I,
)
_EUROPE_ONLY = re.compile(
    r"\b(?:must|need\s+to|required\s+to)\s+(?:be\s+)?(?:based|located|reside|live)\s+in\s+(?:the\s+)?(?:uk|eu|europe|united\s+kingdom)\b|"
    r"\bright\s+to\s+work\s+in\s+(?:the\s+)?(?:uk|eu|europe|united\s+kingdom)\b",
    re.I,
)

# Title words and the least years of experience that usually go with them. A two-year engineer
# shouldn't be sent Staff or Principal roles just because the stack fits.
_SENIOR_TITLES: list[tuple[re.Pattern, int, str]] = [
    (re.compile(r"\b(?:vp|vice\s+president|chief(?!\s+of\s+staff)|cto|head\s+of|director|distinguished)\b", re.I), 8, "leadership role"),
    (re.compile(
        r"\b(?:principal|(?<!\bof\s)(?<!\bsupport\s)(?<!\boperations\s)staff"
        r"(?!\s+(?:accountant|assistant|nurse|member|coordinator)))\b",
        re.I,
    ), 7, "staff or principal role"),
    (re.compile(
        r"\b(?:tech\s+lead|team\s+lead|engineering\s+manager|"
        r"lead(?!\s+(?:gen|generation|management|research|qualifier|scoring)))\b",
        re.I,
    ), 4, "lead role"),
    (re.compile(r"\b(?:senior|sr\.?)\b", re.I), 3, "senior role"),
]

# Without shared skills or shared work, a match rests only on logistics (remote, full time, level).
# Jobs that list what they need must share something with the resume to cross MATCH_THRESHOLD;
# bare posts that list nothing ("hiring SDEs, DM me") can still match, but rank below real fits.
NO_EVIDENCE_CAP = MATCH_THRESHOLD - 5
SPARSE_POST_CAP = 62


def _restricted_elsewhere(job: Job, wanted: set[str]) -> bool:
    raw = getattr(job, "__dict__", {}).get("raw_text") or ""  # never trigger a lazy load of deferred raw_text
    blob = " ".join([job.title or "", job.location or "", job.summary or "", raw[:3000]])
    if "us" not in wanted and _US_ONLY.search(blob):
        return True
    if "europe" not in wanted and _EUROPE_ONLY.search(blob):
        return True
    return False


def _too_senior(title: str, yrs: int) -> Optional[str]:
    for rx, need, label in _SENIOR_TITLES:
        if rx.search(title or ""):
            return label if yrs < need else None
    return None


from functools import lru_cache


@lru_cache(maxsize=512)
def _scan_stack_text(blob: str) -> frozenset[str]:
    if not blob:
        return frozenset()
    return frozenset(key for key, rx in _CONCRETE_STACK_RX.items() if rx.search(blob))


def _extract_concrete_stack(*chunks: str, skill_list: list[str] | set[str] = ()) -> set[str]:
    found: set[str] = set()
    for s in skill_list or ():
        c = career.canonical_skill(s)
        if c in _CONCRETE_STACK_RX:
            found.add(c)
    blob = " ".join(c for c in chunks if c)
    if blob:
        found |= _scan_stack_text(blob)
    return found


def person_tracks(p: Profile) -> list[str]:
    """Their picked kinds of work, else what their resume's actual work shows (worked out once and kept).

    Upgrades legacy 'web' profiles to frontend / backend / fullstack using the resume.
    """
    cp = career.profile_for(p)
    if (not p.tracks or p.tracks == ["web"]) and p.resume_text:
        inferred = cp.get("tracks") or kinds.infer_tracks(p.resume_text, p.resume_summary or "") or []
        if inferred:
            p.tracks = inferred
    return p.tracks or []


def entry_level(job: Job) -> bool:
    return (job.level in ("intern", "fresher") or job.job_type == "internship" or job.min_years == 0
            or bool(_ENTRY_TITLE.search(job.title or "")))


def score(job: Job, p: Profile) -> Fit:
    reasons: list[str] = []
    pts = 0

    cp = career.profile_for(p)
    wp = career.job_profile_for(job)
    has_resume = bool((p.resume_text or "").strip())

    # ---------------------------------------------------------------- Hard blockers
    # Experience comes from the person's pick or their resume. While it's unknown we don't guess
    # a level either way (the matches page asks them for it).
    known = p.experience_years is not None
    yrs = p.experience_years or 0
    if known and job.min_years is not None and job.min_years > yrs + 1:  # one year short is still worth a try
        return Fit(0, blocked=f"needs {job.min_years}+ years")
    if known and job.level == "experienced" and job.min_years is None and yrs < 2:
        return Fit(0, blocked="experienced hires only")
    if known and yrs >= 2 and entry_level(job):
        return Fit(0, blocked="entry-level role")
    if known and (too_senior := _too_senior(job.title or "", yrs)):
        return Fit(0, blocked=too_senior)

    if job.rank == 0:  # sonar.quality: the post never says what the job is
        return Fit(0, blocked="unclear job title")
    if known and yrs < 2 and (job.exp_years or 0) > yrs + 1:
        return Fit(0, blocked=f"needs {job.exp_years}+ years")

    jm = job.market or "india"
    wanted = set(effective_markets(p))
    if is_foreign_regional_remote(job.location or "", wanted):
        return Fit(0, blocked="outside your markets")
    # A remote role counts only when it's in a market they picked or open worldwide. "Remote, United
    # States" is a US job, even for someone who picked worldwide remote.
    in_market = jm in wanted or (job.remote and p.remote_ok and jm == "global")
    if not in_market:
        return Fit(0, blocked="outside India" if wanted == {"india"} else "outside your markets")
    if p.needs_visa and job.visa == "no":
        return Fit(0, blocked="doesn't sponsor visas")
    if _restricted_elsewhere(job, wanted):
        return Fit(0, blocked="only open to people in another country")
    if p.job_field and job_fields.of_job(job) != p.job_field:  # the person picked Tech only, or non-tech only
        return Fit(0, blocked="tech jobs only" if p.job_field == job_fields.TECH else "non-tech jobs only")
    if p.roles and job.role_category and job.role_category != "other" and job.role_category not in p.roles:
        return Fit(0, blocked="other role")

    # Resolve engineering tracks using BOTH the job title and description (via work_profile),
    # and the person's resume-derived or picked tracks.
    p_tracks = person_tracks(p)
    j_tracks = set(wp.get("tracks") or [])
    why_not = kinds.blocked(job.title, job.role_category, p_tracks, p.hidden_words or [], job_track_set=j_tracks)
    if why_not:
        return Fit(0, blocked=why_not)

    # Even when job_field isn't explicitly set, an engineering profile shouldn't match non-tech
    # "other"/uncategorized posts (e.g. teaching, generic non-tech "Open role") that bypass the
    # role_category and tracks.blocked checks above.
    if (
        not p.job_field
        and p_tracks
        and (not p.roles or set(p.roles) <= job_fields.TECH_CATEGORIES)
        and (not job.role_category or job.role_category == "other")
        and job_fields.of_job(job) != job_fields.TECH
    ):
        return Fit(0, blocked="not a tech role")

    # Data Scientist / Data Engineer / MLOps / Hadoop specialist guard: a web/mobile engineer
    # whose resume mentions "AI" or "LLM" shouldn't get Lead Data Scientist or PySpark Data Engineer.
    p_primary = cp.get("primary_track") or ""
    p_themes_set = set(cp.get("work_themes") or [])
    if (
        p_primary in ("frontend", "backend", "fullstack", "mobile")
        and "data" not in (p.roles or [])
        and not (p_themes_set & {"ml_modeling", "data_pipelines", "bi_analytics"})
        and _DATA_SPECIALIST_TITLE.search(f"{job.title or ''} {' '.join(job.skills or [])}")
    ):
        return Fit(0, blocked="data/ML specialist role")

    # Concrete tech-stack guard: if a tech job explicitly specifies languages/frameworks
    # (e.g. VB6 / .NET / C# or PySpark / Hadoop) and the candidate has concrete tech skills
    # on their resume with ZERO overlap, block instead of matching on generic points.
    if job.role_category in ("software", "data") and has_resume:
        j_concrete = _extract_concrete_stack(
            job.title or "", job.summary or "", (job.raw_text or "")[:1200],
            skill_list=list(job.skills or []) + list(wp.get("core_skills") or []),
        )
        p_concrete = _extract_concrete_stack(
            p.resume_text or "",
            skill_list=list(p.skills or []) + list(cp.get("core_skills") or []) + list(cp.get("secondary_skills") or []),
        )
        # For software engineering roles that name a primary language/framework (e.g. C# / .NET / SQL Server),
        # don't let generic "sql" alone bridge an otherwise unrelated stack.
        if job.role_category == "software" and len(j_concrete - {"sql"}) >= 1:
            j_primary_stack = j_concrete - {"sql"}
        else:
            j_primary_stack = j_concrete
        p_expanded = set(p_concrete)
        for sk in list(p_concrete):
            p_expanded |= _STACK_FAMILIES.get(sk, set())
        if j_primary_stack and p_concrete and not (j_primary_stack & p_expanded):
            return Fit(0, blocked="different tech stack")

    if jm == "india" and p.min_stipend and job.stipend_max and job.stipend_max < p.min_stipend:
        return Fit(0, blocked="pays below your minimum")
    if p.job_types and job.job_type and job.job_type not in p.job_types:
        return Fit(0, blocked=f"{job.job_type.replace('_', ' ')} only")

    # City filter can also block before we spend points.
    job_cities = set(job.cities or [])
    wanted_cities = {c for c in (p.cities or []) if CITY_TO_MARKET.get(c) == jm}
    city_pts = 0
    city_reason = ""
    if job_cities and wanted_cities and job_cities & wanted_cities:
        city_pts = 12
        city_reason = ", ".join(sorted(job_cities & wanted_cities))
    elif job.remote and p.remote_ok:
        city_pts = 12
        city_reason = "remote"
    elif not job_cities and not job.remote:
        city_pts = 6  # location unknown: don't punish
    elif wanted_cities:
        return Fit(0, blocked="not in your cities")
    elif job_cities:
        city_pts = 8  # any city in a market the person picked
        city_reason = ", ".join(sorted(job_cities)[:2])

    # ---------------------------------------------------------------- 1. Career role & specialization (max 25 pts)
    resume_tracks = cp.get("tracks") or []
    primary_track = cp.get("primary_track") or (resume_tracks[0] if resume_tracks else "")
    resume_tracks_exp = kinds.expand_tracks(resume_tracks)
    picked_tracks_exp = kinds.expand_tracks(p_tracks)
    resume_roles = set(cp.get("roles") or [])
    picked_roles = set(p.roles or [])

    spec_pts = 0
    role_backed = False

    if j_tracks and (resume_tracks_exp or picked_tracks_exp):
        if primary_track and primary_track in j_tracks:
            spec_pts = 25
            role_backed = True
            reasons.append(f"{_TRACK_SHORT.get(primary_track, primary_track)} background")
        elif j_tracks & resume_tracks_exp:
            spec_pts = 18
            role_backed = True
            matched = sorted(j_tracks & resume_tracks_exp)
            if primary_track == "fullstack" and (set(matched) & kinds.WEB_TRACKS):
                reasons.append("fits your full-stack background")
            else:
                matched_t = matched[0]
                reasons.append(f"{_TRACK_SHORT.get(matched_t, matched_t)} experience")
        elif j_tracks == {"fullstack"} and (resume_tracks_exp & {"frontend", "backend"}):
            # Frontend-only or backend-only candidate on a full-stack role: partial credit only;
            # requires genuine work + domain + stack fit to cross the match bar.
            spec_pts = 6
        elif j_tracks & picked_tracks_exp:
            # User explicitly opted into this track even though their resume shows another.
            spec_pts = 18
            if job.role_category:
                reasons.append(job.role_category)
    else:
        if job.role_category:
            if job.role_category in resume_roles:
                spec_pts = 25
                role_backed = True
                reasons.append(f"{job.role_category} background")
            elif not has_resume and job.role_category in picked_roles:
                spec_pts = 25
                role_backed = True
                reasons.append(job.role_category)
            elif not resume_roles and job.role_category in picked_roles:
                spec_pts = 22
                role_backed = True
                reasons.append(job.role_category)
            elif job.role_category in picked_roles:
                # User clicked this role, but their resume shows a different career focus.
                spec_pts = 12
            elif not picked_roles and not resume_roles:
                spec_pts = 10
        elif not picked_roles:
            spec_pts = 10

    pts += spec_pts

    # ---------------------------------------------------------------- 2. Actual career work & responsibilities (max 20 pts)
    p_themes = set(cp.get("work_themes") or [])
    j_themes = wp.get("work_themes") or []
    theme_overlap = [t for t in j_themes if t in p_themes]

    p_kw = set(cp.get("work_keywords") or [])
    j_kw = set(wp.get("work_keywords") or [])
    kw_overlap = sorted(p_kw & j_kw)

    work_pts = 0
    if j_themes:
        if theme_overlap:
            work_pts = min(16, 8 * len(theme_overlap)) + min(4, 2 * len(kw_overlap))
            labels = [career.WORK_THEME_LABELS[t] for t in theme_overlap[:2] if t in career.WORK_THEME_LABELS]
            if labels:
                reasons.append("similar work: " + ", ".join(labels))
        elif kw_overlap:
            work_pts = min(8, 2 * len(kw_overlap))
    else:
        # Sparse job posting with no extracted work themes: give neutral baseline only when career aligns.
        if kw_overlap and role_backed:
            work_pts = min(14, 8 + 2 * len(kw_overlap))
        elif role_backed:
            work_pts = 12
        elif kw_overlap:
            work_pts = min(8, 2 * len(kw_overlap))

    pts += min(20, work_pts)

    # ---------------------------------------------------------------- 3. Domain / industry fit (max 10 pts)
    p_domains = set(cp.get("domains") or [])
    j_domains = wp.get("domains") or []
    dom_overlap = [d for d in j_domains if d in p_domains]

    if dom_overlap:
        pts += 10 if len(dom_overlap) >= 2 else 8
        d_labels = [career.DOMAIN_LABELS[d] for d in dom_overlap[:2] if d in career.DOMAIN_LABELS]
        if d_labels:
            reasons.append(", ".join(d_labels) + " domain")
    elif not j_domains:
        # Job didn't state an industry domain: small neutral credit when role/track fits.
        pts += 5 if (role_backed or spec_pts >= 18) else 2

    # ---------------------------------------------------------------- 4. Technologies: core vs secondary (max 15 pts)
    j_skills = {career.canonical_skill(s) for s in (job.skills or []) if s}
    j_skills |= {career.canonical_skill(s) for s in (wp.get("core_skills") or []) if s}

    if has_resume:
        p_core = {career.canonical_skill(s) for s in (cp.get("core_skills") or []) if s}
        p_sec = (
            {career.canonical_skill(s) for s in (cp.get("secondary_skills") or []) if s}
            | {career.canonical_skill(s) for s in (p.skills or []) if s}
        ) - p_core
    else:
        p_core = {career.canonical_skill(s) for s in (p.skills or []) if s}
        p_sec = set()

    core_hit = sorted(j_skills & p_core)
    sec_hit = sorted(j_skills & p_sec)

    core_pts = min(15, 4 + 4 * len(core_hit)) if core_hit else 0  # 1->8, 2->12, 3+->15
    sec_pts = min(4, 2 * len(sec_hit)) if sec_hit else 0          # listed-only skills never carry a match alone
    pts += min(15, core_pts + sec_pts)
    if core_hit:
        reasons.append("core stack: " + ", ".join(core_hit[:3]))
    elif sec_hit:
        reasons.append("mentions " + ", ".join(sec_hit[:3]))

    # ---------------------------------------------------------------- 5. Logistics & seniority (max 30 pts)
    pts += city_pts
    if city_reason:
        reasons.append(city_reason)

    if job.job_type and job.job_type in (p.job_types or []):
        pts += 8
        reasons.append(job.job_type.replace("_", " "))
    elif not job.job_type:
        pts += 4

    if known and yrs < 2 and job.level in ("intern", "fresher"):
        pts += 10
        reasons.append("open to freshers" if job.level == "fresher" else "intern role")
    if p.needs_visa and jm == "us" and (job.visa == "yes" or (job.h1b or 0) > 0):
        pts += 8
        reasons.insert(0, "offers visa sponsorship" if job.visa == "yes" else f"{job.h1b:,} H-1B approvals in 2026")
    if known and yrs >= 2 and (job.level == "experienced" or (job.min_years and job.min_years <= yrs + 1)):
        pts += 10
        reasons.append(f"fits your {yrs}+ years")
    elif known and not job.level:
        pts += 5

    if job.stipend_min and p.min_stipend and job.stipend_min >= p.min_stipend:
        reasons.append(f"₹{indian_digits(job.stipend_min)}+/month")

    if has_resume:
        evidence = bool(core_hit or sec_hit or theme_overlap or kw_overlap or dom_overlap)
        states_needs = bool(j_skills or j_themes)
        if states_needs and not evidence:
            pts = min(pts, NO_EVIDENCE_CAP)
        elif not states_needs and not evidence:
            pts = min(pts, SPARSE_POST_CAP)

    return Fit(min(pts, 100), reasons)


def _active_profiles_for(s: Session, job: Job):
    q = (
        select(Profile)
        .join(User, User.id == Profile.user_id)
        .where(User.alerts_paused.is_(False), Profile.resume_text != "")
    )
    conds = [Profile.roles == []]
    if job.role_category:
        conds.append(Profile.roles.contains([job.role_category]))
        conds.append(Profile.career_profile["roles"].contains([job.role_category]))
    if job.skills:
        conds.append(Profile.skills.overlap(job.skills))
    return s.scalars(q.where(or_(*conds)))


def _record(s: Session, user_id: int, job: Job, fit: Fit) -> bool:
    res = s.execute(
        insert(Match)
        .values(user_id=user_id, job_id=job.id, score=fit.score, reasons=fit.reasons, status="new")
        .on_conflict_do_nothing()
        .returning(Match.id)
    )
    # Not res.rowcount: an INSERT ... ON CONFLICT DO NOTHING that skips reports -1, which is truthy.
    return res.scalar() is not None


def match_job(s: Session, job_id: str) -> int:
    """New job → every student it fits. Returns number of new matches."""
    job = s.get(Job, job_id)
    if not job:
        return 0
    n = 0
    for p in _active_profiles_for(s, job):
        fit = score(job, p)
        if fit.blocked or fit.score < MATCH_THRESHOLD:
            continue
        if _record(s, p.user_id, job, fit):
            n += 1
            _after_match(s, p, job, fit)
    return n


BACKFILL_DAYS = 21  # a new or edited profile is matched against this much history
AUTO_APPLY_MAX_AGE = timedelta(days=2)  # never auto-send to old posts found by a backfill


def _recent_jobs(s: Session, days: float, limit: int = 4000):
    since = datetime.now(timezone.utc) - timedelta(days=days)
    return s.scalars(
        select(Job)
        .options(defer(Job.raw_text), defer(Job.search))
        .where(Job.posted_at >= since)
        .order_by(Job.posted_at.desc())
        .limit(limit)
    )


def match_user(s: Session, user_id: int, since_days: float = BACKFILL_DAYS) -> int:
    """New or edited profile → recent jobs that fit. Fast (no model calls), so pages can call it inline."""
    p = s.get(Profile, user_id)
    if not p or not p.resume_text:
        return 0
    prune_user(s, p)
    n = 0
    for job in _recent_jobs(s, since_days):
        fit = score(job, p)
        if fit.blocked or fit.score < MATCH_THRESHOLD:
            continue
        if _record(s, user_id, job, fit):
            n += 1
            _after_match(s, p, job, fit)
    return n


def prune_user(s: Session, p: Profile) -> int:
    """Drop open matches the profile no longer fits (blocked or below MATCH_THRESHOLD),
    and refresh score/reasons on open matches that still fit. Applied, skipped and referral rows stay."""
    stale = []
    for m in s.scalars(select(Match).options(joinedload(Match.job)).where(
        Match.user_id == p.user_id, Match.status.in_(("new", "notified"))
    )):
        fit = score(m.job, p)
        if fit.blocked or fit.score < MATCH_THRESHOLD:
            stale.append(m.id)
        elif m.score != fit.score or m.reasons != fit.reasons:
            m.score = fit.score
            m.reasons = fit.reasons
    if stale:
        s.execute(delete(Match).where(Match.id.in_(stale)))
    return len(stale)


def _after_match(s: Session, p: Profile, job: Job, fit: Fit) -> None:
    from sonar.services import plans

    user = s.get(User, p.user_id)
    if user and plans.instant_alerts(user):  # free users' matches wait for the daily digest
        enqueue(
            s, "notify_matches", {"user_id": p.user_id},
            run_at=datetime.now(timezone.utc) + NOTIFY_BATCH_DELAY,
            dedupe_key=f"notify_matches:{p.user_id}",
        )
    fresh = job.posted_at and job.posted_at >= datetime.now(timezone.utc) - AUTO_APPLY_MAX_AGE
    if p.apply_mode == "auto" and fit.score >= p.auto_apply_min_score and job.direct_email and fresh:
        from sonar.services import actions, gmail

        # Without Gmail nothing can go out, so don't write drafts that pile up unseen. Matches
        # stay open; connecting Gmail runs auto-apply over the ones still fresh.
        if gmail.gmail_connected(s, p.user_id):
            actions.schedule_auto_apply(s, p.user_id)


# Blocker text -> the profile setting a person can change. "needs N+ years" falls through to experience.
_BLOCK_GROUP = {"pays below your minimum": "stipend", "not in your cities": "cities",
                "outside India": "markets", "outside your markets": "markets",
                "experienced hires only": "experience", "entry-level role": "entry",
                "tech jobs only": "field", "non-tech jobs only": "field",
                "other role": "roles", "different tech stack": "kind",
                "data/ML specialist role": "kind"}


@dataclass
class Explain:
    near: list  # (job, fit) pairs that passed every filter but scored under the match bar, best first
    blocked: dict  # stipend / cities / job_type / experience -> posts it removed, biggest first
    checked: int


def explain(s: Session, p: Profile, days: float = BACKFILL_DAYS, near_limit: int = 12,
            exclude: set | None = None) -> Explain:
    """Why a student has few matches: what each filter removed, and the closest posts that didn't make it."""
    near, blocked, checked = [], {}, 0
    for job in _recent_jobs(s, days):
        checked += 1
        if exclude and job.id in exclude:
            continue
        fit = score(job, p)
        if fit.blocked:
            key = (_BLOCK_GROUP.get(fit.blocked) or ("job_type" if fit.blocked.endswith(" only") else
                   "hidden" if fit.blocked.startswith("you hid") else
                   "kind" if fit.blocked.endswith(" role") or fit.blocked == "different kind of work" else "experience"))
            blocked[key] = blocked.get(key, 0) + 1
        elif p.roles and job.role_category not in p.roles and job.role_category not in ("", "other"):
            blocked["roles"] = blocked.get("roles", 0) + 1  # a sales post is never "close" for a software pick
        elif fit.score < MATCH_THRESHOLD and fit.score > 0:
            near.append((job, fit))
    near.sort(key=lambda jf: (-jf[1].score, -jf[0].posted_at.timestamp() if jf[0].posted_at else 0))
    return Explain(near[:near_limit], dict(sorted(blocked.items(), key=lambda kv: -kv[1])), checked)

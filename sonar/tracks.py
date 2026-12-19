"""Kinds of tech work, read from a job title/description and from a person's resume,
so a Frontend engineer isn't sent Backend/Node.js roles just because they wrote "node"
in their skills list, and a web developer isn't sent QA, SAP, embedded or hardware roles.

A job can show several kinds ("Embedded Software Engineer" is software and embedded).
Specialist kinds (QA, ERP platforms, hardware, support, management...) are exclusive:
a job showing one of them fits only people who picked it, whatever else the title says.
Frontend, Backend and Full-stack are distinct disciplines:
- A Full-stack person fits Full-stack, Frontend, and Backend roles.
- A Frontend-only person does NOT fit pure Backend roles (e.g. Node.js Developer, Go Backend).
- A Backend-only person does NOT fit pure Frontend roles (e.g. React/UI Engineer).
"""

from __future__ import annotations

import re

# key -> (label shown to people, title pattern)
TRACKS: dict[str, tuple[str, str]] = {
    "frontend": (
        "Frontend",
        r"front[\s-]?end|\bui\s+(?:engineer|developer|architect)\b|\breact(?:\.?js)?\s+(?:engineer|developer)\b|"
        r"\bangular(?:\.?js)?\s+(?:engineer|developer)\b|\bvue(?:\.?js)?\s+(?:engineer|developer)\b|"
        r"\bnext\.?js\s+(?:engineer|developer)\b|\bsvelte\s+(?:engineer|developer)\b|\bweb\s+ui\b|"
        r"\b(?:senior|sr\.?|lead|staff|junior)?\s*(?:react|angular|vue|svelte|frontend|front-end)\b",
    ),
    "backend": (
        "Backend",
        r"back[\s-]?end|\bnode(?:\.?js)?\s*(?:engineer|developer|dev)\b|\bnode\.?js\b|"
        r"\bgolang\b|\bgo\s+(?:engineer|developer|backend)\b|\bjava\s+(?:engineer|developer|backend)\b|"
        r"\bspring\s?boot\b|\bdjango\b|\bfastapi\b|\bflask\b|\bpython\s+backend\b|"
        r"\bruby\s+on\s+rails\b|\brails\s+(?:engineer|developer)\b|\bphp\b|\blaravel\b|"
        r"\bapi\s+(?:engineer|developer)\b|\bmicroservices?\b|\bdistributed\s+systems?\b|\bserver[\s-]?side\b",
    ),
    "fullstack": (
        "Full-stack",
        r"full[\s-]?stack|\bmern\b|\bmean\b|\bproduct\s+engineer\b|\bfounding\s+(?:software\s+)?engineer\b",
    ),
    "mobile": ("Mobile apps", r"\bandroid\b|\bios\b|react native|\bflutter\b|\bmobile\b|\bkotlin\b|\bswift\b"),
    "ai": ("AI, ML and data", r"\bai\b|\bml\b|machine learning|deep learning|\bllm|gen(?:erative)?\s?ai|\bnlp\b|computer vision|"
                              r"data[\s-]?(scientist|engineer)|\bmlops\b|\bllmops\b|\bapplied scientist|"
                              r"\bpyspark\b|\bhadoop\b|\bdatabricks\b|\bapache\s?spark\b|\bagentic\s?ai\b"),
    "devops": ("DevOps, SRE and cloud", r"devops|\bsre\b|site reliability|\binfra(structure)?\b|\bcloud\b|kubernetes|"
                                        r"\bnetwork\b|systems? engineer|\bplatform\b"),
    "qa": ("QA and testing", r"\bqa\b|quality|\btest(er|ing)?\b|\bsdet\b|validation|verification"),
    "security": ("Security", r"security|vulnerability|\bappsec\b|threat|penetration|\bsoc\b|identity"),
    "erp": ("SAP, Salesforce and other platforms", r"\bsap\b|\babap\b|s/4|\bhana\b|\bodoo\b|salesforce|servicenow|workday|"
                                                    r"\bstibo\b|opentext|exstream|teamcenter|apriso|\bmes\b|power apps|"
                                                    r"power automate|dynamics 365|oracle (apps|ebs|fusion)|base24|\brpa\b|"
                                                    r"uipath|\bpega\b|guidewire|mulesoft|business (technology|systems?) engineer"),
    "hardware": ("Embedded, hardware and core engineering",
                 r"hardware|embedded|firmware|electrical|electronics|mechanical|hydraulic|\bplc\b|automotive|airbag|"
                 r"power systems|controls? design|optical|solder|\bsmt\b|maintenance|field service|\bhil\b|\bmil\b|"
                 r"\bsil\b|\bbms\b|\badas\b|\bqnx\b|\bvlsi\b|\basic\b|\bfpga\b|\brf\b|\bcad\b|purchasing|lab engineer|"
                 r"process engineer|manufacturing|diagnostic|\bpcb\b|\bmbd\b|\bev\b|shift|industr(y|ial) automation"),
    "support": ("Support, solutions and customer engineering",
                r"support engineer|technical services|solutions? engineer|customer (success|engineer)|forward deployed|"
                r"\bfde\b|demo engineer|sales engineer|implementation|pre-?sales|application engineering"),
    "management": ("Engineering management", r"\bmanager\b|\bhead of\b|\bdirector\b|\bvp\b|\bmgr\b|engineering lead|project manage"),
    "research": ("Research", r"research"),
}
WEB_TRACKS = {"frontend", "backend", "fullstack"}
EXCLUSIVE = {"qa", "security", "erp", "hardware", "support", "management", "research"}
_RX = {k: re.compile(rx, re.I) for k, (_, rx) in TRACKS.items()}
LABELS = {k: label for k, (label, _) in TRACKS.items()}
TECH_CATEGORIES = ("software", "data")
_NOT_TECH = re.compile(
    r"recruit|sourcer|talent|\bhr\b|clinical|accountant|\bsales (executive|manager)\b|"
    r"policy\s+analyst|housing\s+analyst|program\s+and\s+policy|government\s+of|claims\s+analyst|medical\s+billing|"
    r"\bteach(?:er|ing)\b|\btutor\b|\bfaculty\b|\bprofessor\b|\blecturer\b",
    re.I,
)
# Stricter pattern for inferring the specialist AI/ML/Data track from a person's resume
# so a full-stack dev who wrote "AI-first startup" or integrated an API isn't flooded with
# PhD Data Scientist / Hadoop / MLOps roles.
_RESUME_AI_RX = re.compile(
    r"machine learning|deep learning|\bpytorch\b|\btensorflow\b|\bmlops\b|\bllmops\b|\bllms?\b|\bgen(?:erative)?\s?ai\b|"
    r"data[\s-]?(scientist|engineer)|\bml\s+engineer\b|\bai\s+engineer\b|\bapplied scientist\b|"
    r"computer vision|\bnlp\b|\bpyspark\b|\bhadoop\b|\bdatabricks\b|fine[- ]?tun(?:e|ing)",
    re.I,
)


def _clean(title: str) -> str:
    return re.sub(r"[_/]+", " ", title or "")  # "IN_RBIC_PLC" and "QA/Tester" read as separate words


def expand_tracks(person_tracks: list[str] | set[str]) -> set[str]:
    """Expand 'fullstack' (and legacy 'web') to the web disciplines a person can work in."""
    out: set[str] = set()
    for t in person_tracks or []:
        if t == "web":
            out |= WEB_TRACKS
        elif t == "fullstack":
            out |= WEB_TRACKS
        elif t in TRACKS:
            out.add(t)
    return out


def job_tracks(title: str) -> set[str]:
    t = _clean(title)
    found = {k for k, rx in _RX.items() if rx.search(t)}
    # "Full Stack Node/React Developer" is fullstack, not separate frontend + backend.
    if "fullstack" in found:
        found -= {"frontend", "backend"}
    elif "frontend" in found and "backend" in found:
        found = (found - {"frontend", "backend"}) | {"fullstack"}
    # "React Native" is mobile, not web frontend.
    if "mobile" in found and "frontend" in found and re.search(r"react\s+native", t, re.I):
        if not re.search(r"front[\s-]?end|\bweb\b", t, re.I):
            found.discard("frontend")
    return found


def infer_tracks(resume_text: str, summary: str = "", *, include_web: bool = True) -> list[str]:
    """A person's kinds of work from their resume when they haven't picked any.

    Skills lists mention "testing", "Android", "Node" or "AWS" in passing, so:
    - Web discipline (frontend vs backend vs fullstack) is classified from experience/projects
      by sonar.career (never from the skills dump).
    - Specialist kinds (QA, SAP, hardware...) only from the summary/header of what they do.
    - Other non-exclusive kinds (mobile, ai, devops) from summary or 3+ mentions in work text.
    """
    out: list[str] = []
    if include_web:
        from sonar.career import _classify_web_discipline, _work_text, split_resume_sections

        sections = split_resume_sections(resume_text or "")
        work = _work_text(sections, summary)
        lead_web = (summary or sections.get("header") or (resume_text or "")[:300]).strip()
        _, web_list = _classify_web_discipline(lead_web, work)
        out.extend(web_list)
        body = _clean(work)
        lead = _clean(summary or sections.get("header") or (resume_text or "")[:300])
    else:
        lead = _clean(summary or (resume_text or "")[:300])
        body = _clean(resume_text)

    for k, rx in _RX.items():
        if k in WEB_TRACKS:
            continue
        pat = _RESUME_AI_RX if k == "ai" else rx
        if pat.search(lead) or (k not in EXCLUSIVE and len(pat.findall(body)) >= 3):
            if k not in out:
                out.append(k)
    return out


def blocked(
    job_title: str,
    role_category: str,
    person_tracks: list[str],
    hidden_words: list[str],
    job_track_set: set[str] | list[str] | None = None,
) -> str:
    """Why this job isn't this person's kind of work, or '' if it is."""
    title = _clean(job_title)
    for w in hidden_words or []:
        if w and re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", title, re.I):
            return f"you hid '{w}'"
    if role_category not in TECH_CATEGORIES or not person_tracks:
        return ""
    if _NOT_TECH.search(title):
        return "not a tech role"

    jt = set(job_track_set) if job_track_set is not None else job_tracks(title)
    # Normalize combined frontend+backend on job side to fullstack
    if "fullstack" in jt:
        jt -= {"frontend", "backend"}
    elif "frontend" in jt and "backend" in jt:
        jt = (jt - {"frontend", "backend"}) | {"fullstack"}

    mine_raw = set(person_tracks)
    mine = expand_tracks(mine_raw)

    # Exclusive specialist kinds (QA, SAP, hardware, support, management, research, security)
    extra = (jt & EXCLUSIVE) - mine
    if extra:
        return f"{LABELS[sorted(extra)[0]].split(',')[0].lower()} role"

    # Engineering discipline separation:
    # - A frontend-only person must never get pure backend roles (e.g. Node.js Developer).
    # - A backend-only person must never get pure frontend roles (e.g. React UI Engineer).
    # - A fullstack person (or legacy 'web') has all of WEB_TRACKS in `mine`, so passes all three.
    if jt and not (jt & mine):
        # Allow a frontend-only or backend-only person to still be evaluated (scored lower) on
        # a full-stack role unless they have zero overlap — wait: if they are strictly frontend
        # and the job is strictly backend, block immediately with a clear reason!
        if jt == {"backend"}:
            return "backend role"
        if jt == {"frontend"}:
            return "frontend role"
        if jt == {"fullstack"} and (mine & {"frontend", "backend"}):
            # Full-stack job for a frontend-only or backend-only person: let scoring decide
            # based on actual work/domain/stack fit (rather than hard-blocking), UNLESS
            # they only have non-web tracks.
            return ""
        return "different kind of work"
    return ""

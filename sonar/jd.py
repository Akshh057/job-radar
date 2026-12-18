"""What a job asks for, pulled out of the full post: requirements, experience, degree and skills.

Posts and career pages open with paragraphs about the company, then list duties, perks and how
to apply. People want only what's required, so the job page shows these bullets and keeps the
full post folded away. Works on the plain text (no AI calls), so it runs on every page view.
"""

from __future__ import annotations

import re

MAX_BULLETS = 12
MAX_LEN = 240

# Section titles as career pages write them. Some pages flatten a section into one line
# ("Required Qualifications Pursuing a Bachelor's..."), so these are also found mid-text.
_REQ_TITLES = [
    "Required Qualifications", "Basic Qualifications", "Minimum Qualifications", "Preferred Qualifications",
    "Desired Qualifications", "Educational Qualifications?", "Qualifications?", "Requirements?",
    "Required Skills", "Key Skills", "Skills Required", "Skills & Experience", "Skills and Experience",
    "Technical Skills", "Skills", "Must[- ]Haves?", "Nice[- ]to[- ]Haves?", "Good[- ]to[- ]Haves?",
    "What You'll Bring", "What You Bring", "What You'll Need", "What You Need", "What You Have",
    "What We're Looking For", "What We Are Looking For", "Who You Are", "About You", "Ideal Candidate",
    "Eligibility(?: Criteria)?", "Education", "Experience Required", "Preferred Experience", "Experience",
    "Who Can Apply", "Tech Stack", "What We Look For",
]
_OTHER_TITLES = [
    "Key Responsibilities", "Roles? (?:and|&) Responsibilities", "Responsibilities", "What You'll Do",
    "What You Will Do", "About the Role", "About the Team", "About the Company", "About the Job", "About Us",
    "Job Title", "Job Description", "Benefits", "Perks(?: and Benefits)?", "What We Offer", "Why Join Us",
    "Why Join", "AI Expectations", "Location", "Compensation", "How to Apply", "Interview Process",
    "Work Mode", "Duration", "Stipend", "Salary",
]
_TITLE = re.compile(r"(?i:%s)" % "|".join(_REQ_TITLES + _OTHER_TITLES))
_REQ_TITLE = re.compile(r"(?i)^(?:%s)\b" % "|".join(_REQ_TITLES))
_OTHER_TITLE = re.compile(r"(?i)^(?:%s)\b" % "|".join(_OTHER_TITLES))
# A title at the start of a line, followed by its content on the same line.
_TITLE_THEN_TEXT = re.compile(r"^(?P<title>(?i:%s))\s*[:\-–?]?\s+(?P<rest>[A-Z0-9(].*)$" % "|".join(_REQ_TITLES + _OTHER_TITLES))
# A title glued into running text after a sentence: start a new line there.
_SPLIT_BEFORE_TITLE = re.compile(r"(?<=[.!?)])\s+(?=(?:%s)\b\s*[:\-–?]?\s+[A-Z(])" % "|".join(
    [t for t in _REQ_TITLES + _OTHER_TITLES if t[0].isupper()]))
_INLINE_BULLET = re.compile(r"\s*[●•▪◦‣■►➤✓✔✅\uf0b7\uf0a7\uf0d8]\s*|(?<=\S)\s{2,}(?=[A-Z])")

# Loose headings in social posts ("🎯 Who Can Apply?", "What we're looking for:").
_REQ_HEAD = re.compile(
    r"requirement|qualification|eligib|criteria|must[- ]?haves?|nice[- ]to[- ]haves?|good[- ]to[- ]haves?|"
    r"preferred|bonus points|skills?|experience|education|competenc|\bstack\b|what we look for|"
    r"what (?:you'll |you will |you )?(?:need|bring|have)|looking for|"
    r"who (?:you are|can apply|should apply)|you (?:have|bring|should have|will need)|about you|"
    r"ideal candidate|candidate profile|desired|is this you",
    re.I,
)
_OTHER_HEAD = re.compile(
    r"responsibilit|what you'll do|what you will do|day[- ]to[- ]day|your role|the role|role overview|"
    r"about |who we are|our (?:team|mission|company|story|values)|overview|job description|benefits|perks|"
    r"what we offer|why join|why you'll love|compensation|salary|stipend|how to apply|process|location|"
    r"work mode|duration|equal opportunity|diversity|culture|in this role|you'll (?:work|be|get|gain)|expectations|"
    r"^why\b|what you(?:'ll| will) gain",
    re.I,
)
# Lines that end the requirements part of a social post: the call to apply.
_STOP = re.compile(
    r"interested candidates|share (?:your )?(?:cv|resume)|send (?:your )?(?:cv|resume)|drop (?:your )?(?:cv|resume)|"
    r"apply (?:now|here|at|via|through)|dm me|comment below|\S+@\S+\.\w+|https?://",
    re.I,
)
# The title line LinkedIn puts first: hashtags and "| 30 comments".
_NOISE = re.compile(r"(?:#\w+\s*){2,}|\|\s*\d+\s+comments|comments on linkedin", re.I)
# A sentence that states a requirement, for posts without headings.
_CUE = re.compile(
    r"\b\d+\s*\+\s*(?:years?|yrs?)\b|\b\d+\s*(?:-|–|to)\s*\d+\s*(?:years?|yrs?)\b|\b(?:years?|yrs?) of (?:experience|exp)\b|"
    r"\bexperience (?:in|with)\b|\bproficien|\bknowledge of\b|\bfamiliar(?:ity)? with\b|"
    r"\bstrong (?:understanding|knowledge|grasp|skills?|communication)\b|\bdegree\b|\bgraduates?\b|"
    r"\bmust (?:have|know|be)\b|\bhands[- ]on (?:experience|knowledge)\b|\bskills? in\b|\bexpertise in\b|"
    r"\bunderstanding of\b|\bbachelor|\bmaster's\b|\bfreshers?\b|\b20\d\d batch\b",
    re.I,
)
# "Label: content" lines whose label says the content is a requirement.
_COLON_REQ = re.compile(
    r"\b(?:skills?|stack|qualifications?|requirements?|eligibility|education|must[- ]haves?|nice[- ]to[- ]haves?|"
    r"what we look for|looking for|who can apply)\b|^(?:(?:years of |work |prior |relevant )?experience(?: required)?|exp)$",
    re.I)
_KEY_FACT = re.compile(
    r"^((?:educational |minimum |required |key |technical )?(?:experience|exp|skills?|must[- ]have|qualifications?|"
    r"education|eligibility|requirements?|tech(?:nical)? stack|batch|degree))\s*[:\-–]\s*(.{2,})$", re.I)
_BULLET = re.compile(r"^(?:[\uf0b7\uf0a7\uf0d8\s\-–—•·●▪▫◦‣○■□►▶➤➢✓✔☑*#>]+|\s*(?:\d{1,2}|[a-z])[.)]\s+)", re.I)
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍]")


def _clean(line: str) -> str:
    line = _EMOJI.sub("", line).replace("**", "").replace("__", "")
    line = _BULLET.sub("", line)
    return re.sub(r"\s+", " ", line).strip(" :-–")


def _heading(raw: str, clean: str) -> str:
    """'req', 'other' or '' for a line that is (or isn't) a section heading."""
    if not clean or len(clean) > 80 or len(clean.split()) > 10:
        return ""
    if clean.endswith(".") and not clean.endswith("etc."):
        return ""
    if _REQ_TITLE.match(clean) and len(clean.split()) <= 4:
        return "req"
    if _OTHER_TITLE.match(clean) and len(clean.split()) <= 4:
        return "other"
    looks = raw.rstrip().endswith((":", "?")) or clean.istitle() or clean.isupper() or len(clean.split()) <= 5
    if not looks:
        return ""
    if _REQ_HEAD.search(clean) and not re.match(r"(?i)(?:key )?responsibilit|about ", clean):
        return "req"
    if _OTHER_HEAD.search(clean) or raw.rstrip().endswith(":"):
        return "other"
    return ""


def _short(text: str) -> str:
    if len(text) <= MAX_LEN:
        return text
    return text[:MAX_LEN].rsplit(" ", 1)[0].rstrip(" ,;(-") + "…"


def _sentences(text: str) -> list[str]:
    """A paragraph becomes one bullet per sentence."""
    if len(text) <= 140:
        return [text]
    return [p.strip() for p in re.split(r"(?<=[.;!?])\s+(?=[A-Z])", text) if len(p.split()) >= 2]


_STARTS_BULLET = re.compile(r"^\s*(?:[-–—•·●▪◦‣■►➤✓✔*\uf0b7\uf0a7\uf0d8]|\d{1,2}[.)])\s")


def _lines(raw_text: str) -> list[tuple[str, bool]]:
    """(line, is_list_item). A list item is never a section heading, even "Strong problem-solving skills"."""
    text = (raw_text or "").replace("\r", "").replace("’", "'").replace("‘", "'")
    text = _SPLIT_BEFORE_TITLE.sub("\n", text)
    out = []
    for line in text.split("\n"):
        for i, piece in enumerate(_INLINE_BULLET.split(line)):
            out.append((piece, i > 0 or bool(_STARTS_BULLET.match(piece))))
    return out


_CRUMB_WORD = re.compile(r"\b(?:hiring|careers?|jobs?|full[- ]?time|part[- ]?time|internships?|linkedin|apply)\b", re.I)


def _is_crumb(b: str) -> bool:
    if " | " not in b:
        return False
    parts = [p.strip() for p in b.split(" | ")]
    return any(_CRUMB_WORD.search(p) or p.endswith(("…", "...", "..")) for p in parts)


def requirements(raw_text: str) -> list[str]:
    """Bullets of what the post requires, in its own words. [] when it doesn't say."""
    lines = _lines(raw_text)
    out: list[str] = []
    in_req = False
    for raw, item in lines:
        clean = _clean(raw)
        if not clean or _NOISE.search(clean):
            continue
        fact = _KEY_FACT.match(clean)
        if fact and len(clean) <= MAX_LEN and not _STOP.search(clean):
            out.append(f"{fact.group(1).strip().capitalize()}: {fact.group(2).strip()}")
            continue
        both = _TITLE_THEN_TEXT.match(clean)
        if both and len(both.group("rest").split()) >= 3:
            in_req = bool(_REQ_TITLE.match(both.group("title")))
            if in_req:
                out += _sentences(both.group("rest"))
            continue
        kind = _heading(raw, clean) if not item or raw.rstrip().endswith(":") else ""
        if kind:
            in_req = kind == "req"
            continue
        head, colon, rest = clean.partition(":")
        if colon and rest.strip() and len(head.split()) <= 10 and _COLON_REQ.search(head) \
                and not _OTHER_HEAD.search(head) and not _STOP.search(clean):
            # "Stack: Go, Python" or "What we look for in all of these: product mindset, ..."
            out += [f"{head.strip()}: {rest.strip()}"] if len(head.split()) <= 3 else _sentences(rest.strip())
            continue
        if in_req:
            if _STOP.search(clean):
                in_req = False
                continue
            if colon and len(head.split()) <= 4 and _OTHER_HEAD.search(head):
                continue  # "Office Location: ..." inside a requirements list
            if len(clean.split()) >= 2:
                out += _sentences(clean)
    if not out:  # no headings: keep the sentences that state a requirement
        for raw, _ in lines:
            clean = _clean(raw)
            if not clean or _STOP.search(clean) or _NOISE.search(clean) or clean.lower().startswith("about "):
                continue
            out += [p for p in _sentences(clean) if _CUE.search(p) and len(p.split()) >= 3]
    seen, bullets = set(), []
    for b in out:
        b = _short(b.strip())
        key = b.lower()
        # "Full-Time | Internship" or "Acme is hiring | Intern": page-title crumbs copied with the post, not asks.
        # "Skills: Python | FastAPI | SQL" or "B.Tech | B.E. | MCA" are real asks and stay.
        if not b or key in seen or _is_crumb(b):
            continue
        seen.add(key)
        bullets.append(b)
    # "Eligible branches: Computer…" is a cut-off copy of a fuller bullet further down.
    whole = [b for b in bullets if not b.endswith(("…", "..."))]
    bullets = [b for b in bullets
               if not (b.endswith(("…", "...")) and any(w.lower().startswith(b.rstrip(".…").lower()) for w in whole))]
    return bullets[:MAX_BULLETS]


def asks(job) -> dict:
    """Everything the job page shows under "What they're asking for"."""
    from sonar.channels.broadcast import degree, experience

    return {
        "bullets": requirements(job.raw_text or ""),
        "experience": experience(job),
        "degree": degree(job),
        "skills": list(job.skills or [])[:12],
    }

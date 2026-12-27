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


# ---------------------------------------------------------------- the whole post, in sections

# (kind, heading words). The first match wins, so the narrow ones come first.
_KINDS = [(k, re.compile(rx, re.I)) for k, rx in (
    ("legal", r"equal (?:employment )?opportunit|\beeo\b|\bdiversity|inclusion|accommodation|privacy|e-?verify|fair chance|disclaimer|"
              r"background check|pay transparency|applicant (?:notice|rights)|recruit(?:ment|er) (?:fraud|scam|agenc)|fraud|gdpr|"
              r"chancengleichheit|datenschutz"),
    ("nice", r"nice[- ]to[- ]have|good[- ]to[- ]have|bonus|preferred|(?:big |a )?plus(?:es)?\b|desirable|extra points|what sets you apart|von vorteil"),
    ("get", r"benefit|perks|what we (?:offer|provide)|what you(?:'ll| will)? (?:get\b(?! to)|gain|receive)|why (?:join|work|you'll love|us\b|we)|compensation|"
            r"salary|\bpay\b|earnings|we offer|our offer|in it for you|rewards|time off|stipend|remuneration|wir bieten|das bieten|benefits für"),
    ("do", r"responsib|what you(?:'ll| will)? (?:do|be doing|work on|own)|you(?:'ll| will) (?:do|be|own|work)|duties|day[- ]to[- ]day|your (?:role|impact|mission|tasks)|"
           r"in this role|key (?:tasks|activities|deliverables)|scope of work|the job\b|what this opportunity|aufgaben|deine rolle|tätigkeiten|"
           r"accountabilit|how you'll|you will\b|get to do"),
    ("need", r"requirement|qualification|skills?\b|experience|must[- ]haves?|what you(?:'ll| will)? (?:need|bring|have)|you (?:have|bring|should|are)|who you are|about you|"
             r"what we look for|looking for|eligib|ideal candidate|candidate profile|education|who (?:can|should) apply|tech(?:nical)? stack|competenc|criteria|"
             r"is this you|you might be|qualifikation|profil|anforderung|das bringst"),
    ("how", r"how to apply|application process|interview process|next steps|hiring process|to apply|apply now|selection process|what happens next|timeline"),
    ("about", r"^about (?!(?:the |this )?(?:role|job|position|opportunity|you)\b)|who we are|our (?:company|team|mission|story|values|culture|vision|principles)|company (?:overview|description|profile)|"
              r"meet the team|the team\b|the company|life at|operating principles|über uns|wer wir sind"),
    ("role", r"about (?:the |this )?(?:role|job|position|opportunity)|the role|role (?:overview|summary)|job (?:summary|description|overview|purpose)|position (?:overview|summary)|overview|summary|"
             r"the opportunity|description|intro"),
)]
_ORDER = {"role": 0, "do": 1, "need": 2, "nice": 3, "get": 4, "how": 5, "other": 6, "about": 7, "legal": 9}
NAMES = {"role": "About the role", "do": "What you'll do", "need": "What they're asking for", "nice": "Nice to have", "get": "What you get",
         "how": "How to apply", "about": "About the company", "legal": "Company policies"}
_LEGAL_TEXT = re.compile(r"equal (?:employment )?opportunity employer|without regard to|regardless of (?:race|age|gender)|protected veteran|"
                         r"reasonable accommodation|unsolicited (?:resumes?|cvs?)|(?:recruitment|staffing) agenc|fair chance|arrest and conviction|e-verify|privacy (?:policy|notice)", re.I)
_META = re.compile(r"^(?:location|company|title|job title|position|department|type|job type|employment type|date|posted|reports to|req(?:uisition)? id|job id|"
                   r"work mode|duration)\s*[:\-–]\s*.{0,90}$", re.I)


def _kind(heading: str) -> str:
    return next((k for k, rx in _KINDS if rx.search(heading)), "other")


def _is_title(raw: str, clean: str, nxt: str) -> bool:
    """Is this line the title of what follows? Short, no full stop, and something comes after it."""
    if not clean or not nxt or len(clean) > 70 or len(clean.split()) > 9 or clean[-1] in ".,;" or _META.match(clean) or "@" in clean or "http" in clean:
        return False
    if _STARTS_BULLET.match(raw):
        return False
    known = _kind(clean) != "other"
    if raw.rstrip().endswith((":", "?")):
        return len(clean.split()) <= 9 and (known or len(clean.split()) <= 6)
    if clean.isupper() and len(clean) > 3 and re.search(r"[A-Z]{3}", clean):
        return True
    words = [w for w in re.findall(r"[A-Za-zÀ-ÿ']+", clean) if len(w) > 3]
    capped = bool(words) and sum(w[0].isupper() for w in words) >= len(words) * .6
    return known and len(clean.split()) <= 6 and (capped or len(clean.split()) <= 4)


def _is_subtitle(clean: str, item: bool, prev: str, nxt: str) -> bool:
    """A short plain line over a longer one ("Project time expectations"): a title we have no kind for."""
    words = clean.split()
    return (not item and 1 <= len(words) <= 5 and clean[:1].isupper() and clean[-1] not in ".,;!)" and len(nxt.split()) >= 9
            and len(prev.split()) > 6 and not _META.match(clean) and "@" not in clean and "|" not in clean)


_WHO_WE_ARE = re.compile(r"\b(?:is|are|was|were|has been)\b.{0,80}\b(?:company|firm|leader|leading|platform|provider|startup|agency|organi[sz]ation|network|group|"
                         r"mission|trusted by|founded|backed by|world's|global)\b|\bour mission\b|\bfounded in\b|\bwe(?:'re| are) (?:a|an|the)\b", re.I)


def _company_first(out: list[dict], company: str) -> None:
    """Most posts open with who the company is. That belongs under "About Acme", not above the job itself."""
    roles = [x for x in out if x["kind"] == "role" and x["blocks"]]  # the opening lines, "Overview", "Job description"
    if len([x for x in out if x["blocks"] and x["kind"] != "legal"]) < 2:
        return
    name = company.lower().split(" ")[0]
    about = []
    for sec in roles:
        while sec["blocks"] and sec["blocks"][0][0] == "p":
            text = sec["blocks"][0][1]
            if not (name and text.lower().startswith((name, f"at {name}", "we are ", "we're ", "founded")) and _WHO_WE_ARE.search(text)):
                break
            about.append(sec["blocks"].pop(0))
    if about:
        out.append({"kind": "about", "title": "", "blocks": about})


_ASK_TO_APPLY = re.compile(r"^(?:interested|if interested)\b|\b(?:send|share|drop|email|mail|submit) (?:me |us )?(?:your )?(?:updated )?(?:cv|resume|résumé|application)", re.I)
_JUNK = re.compile(r"^originally posted on|^(?:we're |we are |now |urgent(?:ly)? )?hiring\b\s*[|:!–-]|^company(?: name)?\s*:\s*.{0,60}$|^apply (?:now|here|today)\W*$|^#\w+|^read more|^share this|^show more", re.I)


def sections(raw_text: str, title: str = "", company: str = "") -> list[dict]:
    """The full post as [{kind, title, blocks: [("p", text) | ("ul", [text, ...])]}], in the order people read a job:
    the role, the work, what they want, what you get, then the company, with the legal text last. Nothing is reworded."""
    text = (raw_text or "").replace("\r", "").replace("’", "'").replace("‘", "'").replace("\u200b", "")
    lines = []
    for line in text.split("\n"):
        parts = [p for p in re.split(r"\s*[●•▪◦‣■►➤✓✔✅\uf0b7\uf0a7\uf0d8]\s*", line)] if len(re.findall(r"[●•▪◦‣■►➤✓✔✅\uf0b7]", line)) else [line]
        for i, p in enumerate(parts):
            if p.strip():
                lines.append((p, i > 0 or bool(_STARTS_BULLET.match(p))))
    head = f"{title} at {company}".strip().lower()
    body = []
    told: set[str] = set()
    for n, (raw, item) in enumerate(lines):
        clean = _clean(raw)
        if len(clean) > 14 and clean.lower() in told:  # posts often carry their opening lines twice
            continue
        told.add(clean.lower())
        if not clean or n < 3 and (clean.lower() in (title.lower(), head) or clean.lower().startswith("location:")) or _NOISE.search(clean):
            continue
        if _JUNK.search(clean) or clean.lower() == company.lower() or re.fullmatch(r"\W*", clean):
            continue
        body.append((raw, clean, item))
    out: list[dict] = [{"kind": "role", "title": "", "blocks": []}]
    for i, (raw, clean, item) in enumerate(body):
        nxt = body[i + 1][1] if i + 1 < len(body) else ""
        kind = _kind(clean) if _is_title(raw, clean, nxt) else ""
        if kind and (kind != "other" or not out[-1]["blocks"]):
            out.append({"kind": kind, "title": clean, "blocks": []})
            continue
        if kind or _is_subtitle(clean, item, body[i - 1][1] if i else "", nxt):
            out[-1]["blocks"].append(("h", clean))
            continue
        if raw.rstrip().endswith(":"):  # "On this project you will:"
            out[-1]["blocks"].append(("p", clean + ":"))
            continue
        both = _TITLE_THEN_TEXT.match(clean)
        if both and not item and len(both.group("rest").split()) >= 6:
            out.append({"kind": _kind(both.group("title")), "title": both.group("title"), "blocks": []})
            clean = both.group("rest").strip()
        sec = out[-1]
        if _ASK_TO_APPLY.search(clean) and sec["kind"] in ("do", "need", "nice", "get"):
            sec = {"kind": "how", "title": "", "blocks": []}
            out.append(sec)
        if _LEGAL_TEXT.search(clean) and len(clean) > 80 and sec["kind"] != "legal":
            sec = {"kind": "legal", "title": "", "blocks": []}
            out.insert(len(out) - 1, sec)  # one paragraph among others: the section around it goes on
        blocks = sec["blocks"]
        # Career pages lose their bullets on the way here: short lines one after another are a list.
        listy = item or sec["kind"] in ("do", "need", "nice", "get") and len(clean) <= 260
        if listy and blocks and blocks[-1][0] == "ul":
            blocks[-1][1].append(clean)
        elif listy and (item or len(clean) < 260 and (nxt or blocks)):
            blocks.append(("ul", [clean]))
        else:
            blocks.append(("p", clean))
    _company_first(out, company)
    merged: dict[str, dict] = {}
    order: list[dict] = []
    for sec in out:
        # A lead-in line ("On this project, you will:") and a single lonely bullet read better as text.
        sec["blocks"] = [("p", b[0]) if t == "ul" and len(b) == 1 else (t, b) for t, b in sec["blocks"]]
        while sec["blocks"] and sec["blocks"][-1][0] == "h":  # a title with nothing under it
            sec["blocks"].pop()
        if not sec["blocks"]:
            continue
        if sec["kind"] != "other" and sec["kind"] in merged:
            first = merged[sec["kind"]]
            if sec["title"] and sec["kind"] in ("about", "get", "need", "do", "role") and _clean(sec["title"]).lower() not in (NAMES[sec["kind"]].lower(),):
                first["blocks"].append(("h", sec["title"]))
            first["blocks"] += sec["blocks"]
            continue
        if sec["kind"] == "other":
            sec["title"] = sec["title"] or "More details"
        else:
            merged[sec["kind"]] = sec
            sec["title"] = NAMES[sec["kind"]]
        order.append(sec)
    return sorted(order, key=lambda x: _ORDER[x["kind"]])

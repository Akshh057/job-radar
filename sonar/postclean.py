"""Tidy what a hiring post gives us: the company, a hashtag-glued title, and the country.

Hiring posts are messy. The company field is often the poster's own name ("Nisha Shendge"),
or two lines glued together ("FLUTTER DEVELOPER\\nAppZime Technologies"). Titles built from
hashtags read "Wearehiring Sunfiretechnologies Devops". A post from Lahore with no city we
know ended up tagged "global". These helpers fix what can be fixed from the post itself.
"""

from __future__ import annotations

import re

from sonar import ai
from sonar.markets import FOREIGN_COUNTRY_RE, INDIA_RE

# ---------------------------------------------------------------- company

_FREE_MAIL = {
    "gmail", "googlemail", "yahoo", "ymail", "outlook", "hotmail", "live", "msn", "icloud", "me", "aol",
    "proton", "protonmail", "rediffmail", "rediff", "zoho", "gmx", "mail", "yandex", "inbox", "pm",
}
_SYMBOLS = re.compile(r"[\u2600-\u27bf\U0001F000-\U0001FAFF\u200d\ufe0f®™©]+")
_AT_COMPANY = re.compile(r"(?:\bat\b|@|\|)\s*([A-Z][\w&.\- ]{1,60}?)(?:\s*(?:\||,|·|•|-\s|$))")
_TITLE_ONLY = re.compile(r"^(?:[A-Z][A-Z .&/+-]{2,})$")  # "FLUTTER DEVELOPER": a heading, not a company


def _same(a: str, b: str) -> bool:
    return bool(a and b) and ai.normalise_company(a) == ai.normalise_company(b)


def tidy_company(name: str) -> str:
    """One clean line: the last real line of a multi-line field, without emoji or ®."""
    lines = [_SYMBOLS.sub("", ln).strip(" ,;:-|·•") for ln in (name or "").splitlines()]
    lines = [ln for ln in lines if ln]
    if not lines:
        return ""
    real = [ln for ln in lines if not _TITLE_ONLY.match(ln)] or lines
    return re.sub(r"\s{2,}", " ", real[-1]).strip()[:200]


def company_from_email(email: str) -> str:
    """'kabir@swiggy.in' -> 'Swiggy'. Nothing for Gmail and other personal mail."""
    m = re.search(r"@([\w.-]+)", email or "")
    if not m:
        return ""
    labels = [x for x in m.group(1).lower().split(".") if x]
    while len(labels) > 1 and labels[-1] in ("com", "in", "co", "org", "net", "io", "ai", "uk", "us", "biz", "info"):
        labels.pop()
    name = labels[-1] if labels else ""
    if not name or name in _FREE_MAIL or len(name) < 3:
        return ""
    return name.capitalize()


def company_from_headline(headline: str) -> str:
    """'Talent Partner at Swiggy | Ex-Zomato' -> 'Swiggy'."""
    m = _AT_COMPANY.search(headline or "")
    return tidy_company(m.group(1)) if m else ""


def pick_company(company: str, poster_name: str, poster_title: str, email: str, poster_type: str) -> str:
    """The hiring company, never a person's name. '' when the post doesn't say."""
    c = tidy_company(company)
    personal = poster_type != "company" and (not c or _same(c, poster_name) or _same(c, tidy_company(poster_name)))
    if not personal:
        return c
    return company_from_headline(poster_title) or company_from_email(email) or ""


# ---------------------------------------------------------------- title

# Hashtag words that say "we're hiring" and nothing about the job.
_GLUE_FILLER = re.compile(
    r"^(?:(?:we)?(?:are)?(?:now)?hiring(?:now|alert|alerts|update)?|urgent(?:ly)?hiring|immediate(?:ly)?hiring|"
    r"\w*jobs|\w*jobalerts?|\w*opportunit(?:y|ies)|\w*openings?|\w*vacanc(?:y|ies)|freshers?hiring|"
    r"opentowork|careers?|immediatejoiners?|\w+hiring)$", re.I)
# A glued company name from a hashtag: "Sunfiretechnologies", "Facilitiessolutions".
_PLAIN_WORDS = {"hiring", "job", "jobs", "career", "careers", "opportunity", "opportunities", "opening",
                "openings", "vacancy", "vacancies"}
_GLUE_COMPANY = re.compile(r"^[a-z]{3,}(?:technologies|technology|solutions|consulting|labs|infotech|"
                           r"softwares?|systems|services|ventures|group|global|pvt|ltd|limited|infrastructure)$", re.I)
_GLUE_ROLE = re.compile(r"^([a-z]{2,}?)(intern|developer|engineer|analyst|executive|manager|designer|tester|"
                        r"architect|consultant|specialist|lead|recruiter)$", re.I)
_PREFIX = {
    "businessdevelopment": "Business Development", "frontend": "Frontend", "backend": "Backend",
    "fullstack": "Full Stack", "dotnet": ".NET", "digitalmarketing": "Digital Marketing",
    "datascience": "Data Science", "machinelearning": "Machine Learning", "uiux": "UI/UX", "nodejs": "Node.js",
    "node": "Node.js", "ios": "iOS", "devops": "DevOps", "socialmedia": "Social Media",
}
_WORD = {"devops": "DevOps", "csharp": "C#", "dotnet": ".NET", "esg": "ESG", "qa": "QA", "hr": "HR", "seo": "SEO",
         "ui": "UI", "ux": "UX", "ai": "AI", "ml": "ML", "sap": "SAP", "aws": "AWS"}
_ROLE_NOUN = re.compile(
    r"\b(intern|internship|trainee|developer|engineer|analyst|manager|executive|designer|devops|qa|tester|lead|"
    r"officer|specialist|associate|consultant|accountant|trainer|assistant|representative|recruiter|architect|"
    r"scientist|writer|editor|teacher|professor|faculty|nurse|doctor|technician|coordinator|administrator|admin|"
    r"agent|supervisor|director|head|marketer|strategist|operator|controller|planner|sales|marketing|hr|"
    r"support|programmer|fresher|graduate)s?\b", re.I)


def _unglue(tok: str) -> str:
    low = tok.lower()
    if low in _WORD:
        return _WORD[low]
    m = _GLUE_ROLE.match(low)
    if m and len(tok) >= 7:
        pre, role = m.group(1), m.group(2).capitalize()
        pre = _PREFIX.get(pre) or _WORD.get(pre) or (pre.upper() if len(pre) <= 3 else pre.capitalize())
        return f"{pre} {role}"
    return tok


def unglue_title(title: str, company: str = "") -> tuple[str, bool]:
    """Strip hashtag filler from a title and split glued role words.
    Returns (title, True if it looked like a hashtag title)."""
    toks = (title or "").split()
    if not toks:
        return "", False
    key = ai.normalise_company(company)
    kept, hashtag = [], False
    for tok in toks:
        bare = tok.strip("#")
        if bare.lower() in _PLAIN_WORDS:  # "Hiring for Data Analyst": clean_title's own filler rules handle these
            kept.append(bare)
            continue
        if _GLUE_FILLER.match(bare) or (_GLUE_COMPANY.match(bare) and not _ROLE_NOUN.search(bare)):
            hashtag = True
            continue
        if key and ai.normalise_company(bare) == key and len(toks) > 1:
            hashtag = True
            continue
        kept.append(_unglue(bare))
    out = " ".join(kept)
    if re.search(r"\bintern\b", out, re.I):
        out = re.sub(r"^internship\s+", "", out, flags=re.I)
    if hashtag and not _ROLE_NOUN.search(out):
        out = ""  # what's left is a company or a place, not a role
    return out.strip(), hashtag


# ---------------------------------------------------------------- country

_MORE_INDIA = re.compile(
    r"\b(dehradun|nashik|ludhiana|odisha|bhubaneswar|bhuj|damoh|lucknow|surat|vadodara|baroda|nagpur|bhopal|"
    r"patna|mysuru|mysore|thiruvananthapuram|trivandrum|visakhapatnam|vizag|kanpur|agra|varanasi|ranchi|raipur|"
    r"guwahati|mangaluru|mangalore|madurai|rajkot|goa|kerala|karnataka|maharashtra|gujarat|rajasthan|"
    r"tamil nadu|telangana|andhra pradesh|haryana|uttar pradesh|madhya pradesh|bihar|west bengal|uttarakhand|"
    r"jharkhand|chhattisgarh|assam|haridwar|thane|navi mumbai|faridabad|ghaziabad|greater noida|mohali|"
    r"jalandhar|amritsar|jodhpur|udaipur|ajmer|kota|sirohi|aurangabad|kolhapur|vijayawada|tirupati|"
    r"warangal|hubli|belgaum|belagavi|jammu|srinagar|shimla|siliguri|durgapur|jamshedpur|gwalior|jabalpur)\b",
    re.I)
_INDIA_TEXT = re.compile(r"(\+91[\s-]?\d|₹|\binr\b|\blpa\b|\blakhs?\b|\bcrores?\b|\bctc\b)", re.I)
_ELSEWHERE = re.compile(
    r"\b(lahore|karachi|islamabad|rawalpindi|faisalabad|peshawar|multan|pakistan|nepal|kathmandu|lalitpur|"
    r"pokhara|dhaka|bangladesh|colombo|sri lanka|nairobi|kenya|lagos|nigeria|jakarta|tangerang|indonesia|"
    r"kuala lumpur|sabah|malaysia|manila|cebu|philippines)\b|\+92[\s-]?\d|\+977[\s-]?\d|\+880[\s-]?\d", re.I)


def is_india(text: str) -> bool:
    return bool(INDIA_RE.search(text or "") or _MORE_INDIA.search(text or ""))


def refine_market(market: str, location: str, remote: bool, text: str) -> str:
    """Correct a post's market from what the post itself says.

    An on-site job tagged "global" (no city we knew) or a post with no location at all is
    placed by its own words: an Indian city, state, +91 number or rupee pay makes it India;
    a Pakistani, Nepali or other city we don't serve makes it "other", so it is never
    shown as open to the world."""
    loc = location or ""
    if is_india(loc):
        return "india"
    if _ELSEWHERE.search(loc) and not remote:
        return "other"
    if market not in ("global", "india") or (market == "global" and remote) or (market == "india" and loc):
        return market
    head = (text or "")[:3000]
    india = is_india(head) or bool(_INDIA_TEXT.search(head))
    elsewhere = bool(_ELSEWHERE.search(head)) or bool(FOREIGN_COUNTRY_RE.search(head))
    if india and not elsewhere:
        return "india"
    if elsewhere and not india:
        return "other"
    return market

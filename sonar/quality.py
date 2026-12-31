"""What a job looks like to the person reading the list: a real title, the right group, the
experience it needs, and whether the same opening is already shown.

`apply(job)` works these out and stores them, so every list, alert and channel agrees:

- title      cleaned ("Urgenthiring Hiring Frontenddeveloper" -> "Frontend Developer"), or read
             again from the post when the saved one says nothing ("Open role")
- company    emptied when it is only the name of the person who posted (their name is Pro anyway)
- field      tech | other (sonar.fields)
- rank       0 = no usable title, kept off lists; 1 = core software, data and AI work;
             2 = everything else
- exp_years  years of experience it needs, from the post or, failing that, from the title
- visa       yes | no | '': whether the posting says it sponsors work visas (sonar.visa)
- h1b        H-1B petitions the company got approved last year (sonar.h1b)
- open_to    remote jobs: the countries that may apply, or anywhere (sonar.eligibility)
- group_key  company + title without the city, so one opening posted for nine cities shows once

Career pages and job feeds write proper titles; posts don't, so only posts get the heavy cleaning.
Bump VERSION when a rule changes: the scheduler then reworks stored jobs, newest first.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Optional
from urllib.parse import unquote

from sonar import eligibility, fields, h1b, visa

VERSION = 7
UNLISTED, CORE, REST = 0, 1, 2

# ---------------------------------------------------------------- experience

# Chips on the job lists: key -> (label, lowest years, highest years or None)
BANDS: dict[str, tuple[str, int, Optional[int]]] = {
    "0-1": ("Entry level, 0–1 years", 0, 1),
    "2-4": ("2–4 years", 2, 4),
    "5-7": ("5–7 years", 5, 7),
    "8+": ("8+ years", 8, None),
}

_INTERN = re.compile(r"\b(intern|interns|internship|apprentice(?:ship)?|trainee|working student|werkstudent\w*|co-?op)\b", re.I)
_ENTRY = re.compile(r"\b(new[- ]grads?|graduates?|freshers?|entry[- ]level|junior|jr|early[- ]career|campus|"
                    r"(?:sde|swe|engineer|developer|analyst)[- ]{0,3}(?:1|i))\b", re.I)
_TOP = re.compile(r"\b(staff|principal|distinguished|fellow|director|vp|vice president|head of|head|chief|cto|cpo|"
                  r"(?:senior|sr\.?|group|lead) (?:\w+ ){0,3}manager)\b", re.I)
_MANAGER = re.compile(r"\b(?:engineering|development|delivery|data science|qa|platform|infrastructure) manager\b|"
                      r"\bmanager,? (?:of )?(?:software|engineering|data|machine learning|platform)\b|\barchitect\b", re.I)
_SENIOR = re.compile(r"\b(senior|sr|lead|expert|experienced lead|(?:engineer|developer|scientist|analyst|sde|swe)[- ]?(?:iii|iv|3|4))\b", re.I)
_TWO = re.compile(r"\b(?:engineer|developer|scientist|analyst|sde|swe)[- ]?(?:ii|2)\b", re.I)
_STAFFING = re.compile(r"\bstaff (?:nurse|accountant|member|augmentation|assistant)\b|\bmember of technical staff\b", re.I)


def years_needed(title: str, level: str = "", min_years: Optional[int] = None) -> Optional[int]:
    """Years a job needs. The title sets a floor ("Staff" is never a 2-year job, whatever number the
    description happens to contain); None when neither the title nor the post says."""
    t = _STAFFING.sub(" ", title or "")
    stated = min_years if min_years is not None and 0 <= min_years <= 25 else None
    if _TOP.search(t):
        return max(8, stated or 0)
    if _INTERN.search(t) or level == "intern":
        return 0
    if _MANAGER.search(t):
        return max(6, stated or 0)
    if _SENIOR.search(t):
        return max(3, stated) if stated is not None else 5
    if _TWO.search(t):
        return max(2, stated or 0)
    if _ENTRY.search(t):
        return min(stated or 0, 2)
    if stated is not None:
        return stated
    if level == "fresher":
        return 0
    return 2 if level == "experienced" else None


# ---------------------------------------------------------------- titles

# A title names a job: at least one of these words (or a listed board's own title, which we trust).
_ROLE_NOUN = (
    r"engineers?|developers?|programmers?|coders?|architects?|designers?|scientists?|analysts?|researchers?|testers?|"
    r"managers?|leads?|leaders?|directors?|heads?|officers?|executives?|associates?|assistants?|specialists?|"
    r"consultants?|coordinators?|administrators?|admins?|technicians?|interns?|internships?|trainees?|apprentices?|"
    r"representatives?|agents?|advisors?|advisers?|strategists?|recruiters?|accountants?|auditors?|writers?|editors?|"
    r"copywriters?|marketers?|teachers?|trainers?|tutors?|instructors?|faculty|lecturers?|professors?|nurses?|"
    r"doctors?|pharmacists?|therapists?|physicians?|drivers?|operators?|supervisors?|electricians?|plumbers?|welders?|mechanics?|"
    r"buyers?|planners?|controllers?|counsels?|lawyers?|paralegals?|attorneys?|president|vp|cto|ceo|cfo|coo|"
    r"founder|co-?founder|partner|owner|sre|sdet|sde|swe|dba|bdr|sdr|bde|hrbp|master|chef|cook|clerk|cashier|"
    r"receptionist|producer|artist|animator|illustrator|photographer|videographer|creator|evangelist|advocate|"
    r"economist|statistician|chemist|biologist|surveyor|inspector|estimator|secretary|telecaller|"
    r"superintendents?|assemblers?|workers?|waiters?|waitress(?:es)?|generalists?|detailers?|attendants?|guards?|"
    r"professionals?|baristas?|foreman|helpers?|fitters?|"
    r"support|devops|mlops|sales|accounts payable|scrum master|student|postdoc|fellow|staff|quality assurance|"
    r"service desk|help ?desk|business development|customer success|client success|entwickler\w*|ingenieur\w*"
)
_HAS_ROLE = re.compile(rf"\b(?:{_ROLE_NOUN})\b", re.I)
_VAGUE = re.compile(
    r"^(?:(?:open|multiple|various|several|many|new|exciting|all|current|job|career|remote|urgent|software|sales|"
    r"operations|marketing|finance|hr|data|design|business|content|product|growth|consulting|engineering|tech|and|"
    r"different|immediate|full[- ]?time|it)\s+)*"
    r"(?:roles?|positions?|openings?|opportunit(?:y|ies)|jobs?|vacanc(?:y|ies)|hiring|team|professionals?|candidates?)$|"
    r"^(?:(?:open|multiple|various|several|new|exciting|paid|remote|urgent|full[- ]?time|part[- ]?time|senior|sr|junior|"
    r"regional|the|/|&|and)\s+)*(?:engineers?|developers?|managers?|leads?|leaders?|staff|sales|support|interns?|internships?|partners?|"
    r"owners?|associates?|executives?|specialists?|analysts?|consultants?|students?|officers?|assistants?|heads?|"
    r"directors?|agents?|professionals?|masters?|fellows?|trainees?|freshers?)(?:\s*\(multiple.*)?$|\bmultiple (?:roles|domains|positions|openings)\b", re.I)
_VAGUE_OK = re.compile(r"^(?:software|data|product|design) (?:engineer|developer|intern|internship)s?$", re.I)
# Sentences and slogans, never a title.
_SENTENCE = re.compile(
    r"\b(?:im|i'm|i (?:am|want|will|was|need|can|have)|you|your|we|our|they|please|mention|forget|who|what|why|how|ill|fear|taking|looking|join|apply|"
    r"opportunity|passion|dream|driven|follow|comment|dm|resume|cv|salary|lpa|walk-?in|drive|jobs|hiring\w*|\w+hiring|"
    r"offcampus|placements?|tips|guide|connections?|here|there|this|that|these|those|has|have|been|announce\w*|excited|happy|thrilled)\b|"
    r"https?:|www\.|@|#", re.I)

_SQUASHED = [(re.compile(p, re.I), r) for p, r in (
    (r"\b(?:urgent|urgently|immediate|now|we ?are|were)[- ]?hiring\b", " "), (r"\bwalk-?in-?drive\b", " "),
    (r"\bfull ?stack ?(developer|engineer)s?\b", r"Full Stack \1"),
    (r"\bfront ?end ?(developer|engineer)s?\b", r"Frontend \1"), (r"\bback ?end ?(developer|engineer)s?\b", r"Backend \1"),
    (r"\b(software|java|python|react|angular|node|php|android|ios|flutter|web|cloud|devops|data|ml|ai|qa|network|security|sales|"
     r"golang|salesforce|frontend|backend|test|automation|embedded|graphic|ui|ux|support)(developer|engineer|analyst|scientist|"
     r"designer|architect|tester|intern|trainee)s?\b", r"\1 \2"),
    (r"\breact ?native ?(developer|engineer)s?\b", r"React Native \1"),
    (r"\bmachine ?learning ?(engineer|intern)s?\b", r"Machine Learning \1"), (r"\bmachinelearning\b", "Machine Learning"),
    # hashtags glued on behind the title: "Backend Engineer Backenddevelopment"
    (r"(?<=\w )(?:(?:senior|remote|full)?(?:software|backend|frontend|fullstack|web|product|graphic|data|mobile|app|java|python|"
     r"enterprise|mechanical|automotive)(?:development|developer|engineering|engineer|designer?|jobs?|hiring))\b", " "),
)]
_CASE = {w.lower(): w for w in (
    "AI ML QA UI UX HR IT SQL API AWS GCP SAP iOS PHP BI ERP CRM SRE SDET SDE SEO II III IV .NET C++ C# DevOps MLOps "
    "LLM NLP MBA RN FP&A SecOps SME CRO PPC PMO JavaScript TypeScript Node.js React.js Next.js Vue.js MERN MEAN VMware ServiceNow GenAI GTM US UK VP CTO").split()}
_CASE["net"] = ".NET"
_SMALL = {"of", "and", "for", "in", "to", "the", "with", "at", "on", "by", "cum", "or"}
_LEAD_IN = re.compile(
    r"^(?:(?:the|a|an|our|for|and|at|of|is|are|new(?! grad| business| product| college)|talented|passionate|enthusiastic|"
    r"motivated|skilled|dynamic|smart(?! contract)|strong|position of|\d{1,2}[.)]|ambitious|energetic|qualified|dedicated|exceptional|experienced|hands-on|rockstar|two|three|four|five|multiple|\d{1,2}x?|urgent(?:ly)?|"
    r"immediate|hiring|wanted|required|&)\s+)+", re.I)
_TAIL = re.compile(r"\s+(?:role|roles|position|positions|opening|openings|vacancy|vacancies|job|jobs|hiring|required|"
                   r"needed|wanted|urgently|asap|techhiring|to lead|to join|at|for|in|to|with|and|our|is|are|the)$", re.I)
_GENDER = re.compile(r"\s*[(\[]?\s*\b(?:[mwfdxhgi]\s*[/|]\s*[mwfdxhgi](?:\s*[/|]\s*[mwfdxhgi*]+)?|all genders?)\b\s*[)\]]?", re.I)
_REF = re.compile(r"^\s*\[[^\]]{2,20}\]\s*|\s*[(\[](?:job|req|ref|r|jr)?[-# ]?\d{4,}[)\]]\s*$", re.I)
_CODE_PREFIX = re.compile(r"^(?:[A-Z]{2,6}_)+(?=[A-Za-z])")


def _plain(text: str) -> str:
    """𝗕𝗼𝗹𝗱 letters, percent-encoding and emoji, back to ordinary text."""
    t = text or ""
    if re.search(r"%[0-9a-f]{2}", t, re.I):
        t = unquote(re.sub(r"(?i)(?<![%\w])f0%9d", "%F0%9D", t), errors="ignore")
        t = re.sub(r"%[0-9a-f]{0,2}", " ", t, flags=re.I)
    t = unicodedata.normalize("NFKC", t).replace("\u2010", "-").replace("\u2011", "-").replace("\ufe0f", "")
    if re.search(r"[ÂÃÐâ][\x80-\x9f]", t):  # text decoded with the wrong alphabet
        t = re.sub(r"[ÂÃÐâ]?[\x80-\x9f]+|[ÂÃÐâ](?=\W|$)", " ", t)
    return "".join(" " if unicodedata.category(c) in ("So", "Cs", "Co", "Cn", "Cf", "Cc", "Sk", "Me") else c for c in t)


def _recase(t: str) -> str:
    """Only for titles pulled out of posts: 'SOFTWARE ENGINEER' and 'java developer' read as titles."""
    words = t.split()
    shouting = t.isupper() and len(words) > 1
    out: list[str] = []
    for w in words:
        if out and w.lower() in _SMALL and (shouting or w in (w.lower(), w.capitalize())):
            out.append(w.lower())
            continue
        fixed = _CASE.get(w.lower())
        if fixed:
            out.append(fixed)
        elif shouting or w.islower():
            m = re.match(r"\W*", w).end()
            out.append(w[:m] + w[m:m + 1].upper() + w[m + 1:].lower())
        else:
            out.append(w)
    return " ".join(out)


def clean_listed(title: str) -> str:
    """A career page's own title: only codes, underscores and (m/w/d) go."""
    t = _CODE_PREFIX.sub("", _plain(title).strip())
    t = _REF.sub("", t)
    t = _GENDER.sub(" ", t)
    t = re.sub(r"_+", " ", t)
    t = re.sub(r"\(\s*\)|\[\s*\]", " ", t)
    return re.sub(r"\s+", " ", t).strip(" -–|,:;") or (title or "").strip()


def clean_social(title: str, company: str = "") -> str:
    """A title read out of a post or its web address."""
    t = re.sub(r"[_\n\r]+", " ", _plain(title))
    t = _GENDER.sub(" ", re.sub(r"#", " ", t))
    t = re.sub(r"^\s*(?:job\s+)?(?:role|title|position|designation)\s*[:\-–]\s*", "", t, flags=re.I)
    t = re.sub(r"^\s*\W*\d{1,2}[\W\s]*[.)⃣]\W*", "", t)  # "1. Civil Inspector"
    m = re.search(r"\b(?:is\s+)?(?:urgent(?:ly)?)?\s*hiring\b\s*(?:for\s+)?(?:an?\s+|the\s+)?(.+)$", t, re.I)
    if m and _HAS_ROLE.search(_unsquash(m.group(1))):  # "MailerMen Hiring Software Engineer"
        t = m.group(1)
    t = _unsquash(t)
    if company and len(company) > 2:  # "Oracle Software Engineer" at Oracle keeps it; "Barclays Software Engineer" too
        t = re.sub(rf"^\s*(?:at\s+)?{re.escape(company)}\s*(?:[-–:|]|is\b)\s*", "", t, flags=re.I)
    for _ in range(3):
        before = t
        t = _TAIL.sub("", _LEAD_IN.sub("", t.strip(" -–|,.:;!*•\"'"))).strip(" -–|,.:;!*•\"'")
        if t == before:
            break
    if t.count("(") > t.count(")"):
        t = t[:t.rfind("(")] if len(t) - t.rfind("(") < 4 else t + ")"
    return _recase(re.sub(r"\s+", " ", t)).strip()


def _unsquash(t: str) -> str:
    for rx, rep in _SQUASHED:
        t = rx.sub(rep, t)
    return re.sub(r"\s+", " ", t)


def good_title(t: str) -> bool:
    """A title someone could decide on: names a job, isn't a slogan or a bare 'Engineer'."""
    t = (t or "").strip()
    if not 3 <= len(t) <= 110 or len(t.split()) > 14:
        return False
    if _VAGUE.match(t) and not _VAGUE_OK.match(t):
        return False
    return bool(_HAS_ROLE.search(t)) and not _SENTENCE.search(t)


# Where posts and job bots put the title.
_IN_TEXT = [re.compile(p, re.I | re.M) for p in (
    r"(?:🎯|💼|📌|🧑‍💻|👨‍💻|👩‍💻)\s*(?:role|position|job title|title)?\s*[:\-–]?\s*([^\n🏢@|📍💰]{4,100})",
    r"\b(?:job title|position title|job role|position|role|title|post|designation|vacancy)s?\s*[:\-–]\s*([^\n|•🔹📍]{4,90})",
    r"\b(?:hiring|looking for|recruiting|seeking)\s*(?:alert)?\s*[:!|–\-]+\s*\|?\s*([^\n!|📍]{4,90})",
    r"\bis (?:now )?hiring\s*(?:for)?\s*:?\s*(?:an?\s+)?([^\n!|.📍]{4,90})",
    r"\b(?:hiring|looking for|recruiting|seeking|need)\s+(?:for\s+)?(?:an?\s+|our\s+|the\s+)?((?:[\w+#./&()-]+\s+){0,5}?(?:"
    + _ROLE_NOUN + r"))\b",
)]
_CUT = re.compile(r"\s+(?:at|in|for|with|who|to join|to help|based|location|experience|exp|qualifications?|company|"
                  r"departments?|remote contract|join|on our)\b.*$|\s*[🏢📍💰✅👉🔗].*$|\s*https?:.*$|\s*@\s.*$", re.I | re.S)


def title_from_text(text: str, company: str = "") -> str:
    """The title a post itself gives, or ''."""
    body = "".join(c if c in "\n" else c for c in unicodedata.normalize("NFKC", (text or "")[:2500]))
    for rx in _IN_TEXT:
        for m in rx.finditer(body):
            t = clean_social(_CUT.sub("", m.group(1)), company)
            if good_title(t) and len(t) <= 80:
                return t
    return ""


# ---------------------------------------------------------------- company names

# Career pages often give only a web name ("fieldai"): how the company writes it.
_NAMES = {
    "openai": "OpenAI", "elevenlabs": "ElevenLabs", "clickhouse": "ClickHouse", "langchain": "LangChain", "posthog": "PostHog",
    "1x": "1X", "field-ai": "Field AI", "includedhealth": "Included Health", "lyrahealth": "Lyra Health", "candidhealth": "Candid Health",
    "moderntreasury": "Modern Treasury", "physicalintelligence": "Physical Intelligence", "llamaindex": "LlamaIndex",
    "eightsleep": "Eight Sleep", "motherduck": "MotherDuck", "workos": "WorkOS", "livekit": "LiveKit", "matchgroup": "Match Group",
    "belvederetrading": "Belvedere Trading", "clearcapital": "Clear Capital", "floqast": "FloQast", "levelai": "Level AI",
    "gitlab": "GitLab", "reddit": "Reddit", "nvidia": "NVIDIA", "mongodb": "MongoDB", "doordash usa": "DoorDash", "doordash": "DoorDash", "airbnb": "Airbnb",
    "mistral.ai": "Mistral AI", "grafanalabs": "Grafana Labs", "walmart - internal": "Walmart", "crowdstrike": "CrowdStrike",
    "hellofresh": "HelloFresh", "n8n": "n8n", "roblox": "Roblox", "togetherai": "Together AI", "lucid motors": "Lucid Motors",
}


def company_name(name: str) -> str:
    name = (name or "").strip().rstrip(" ,;-–|")  # "Alkira," is what is left of "Alkira, Inc."
    return _NAMES.get(name.lower(), name)


# ---------------------------------------------------------------- people saved as companies

_COMPANY_WORD = re.compile(
    r"\b(?:inc|llc|ltd|limited|pvt|private|gmbh|plc|corp\w*|co|company|group|holdings?|tech\w*|labs?|solutions?|systems?|"
    r"services?|software|soft|digital|media|studios?|consult\w*|partners?|ventures?|capital|bank|finance|financial|"
    r"global|international|industries|energy|pharma\w*|health\w*|hospital|clinic|university|college|school|academy|"
    r"institute|foundation|trust|ministry|government|jobs?|careers?|hiring|recruit\w*|talent|staffing|hr|hub|network|"
    r"team|agency|marketing|design|india|usa|uk|london|dubai|ai|io|data|cloud|robotics|motors?|foods?|retail|stores?|"
    r"hotels?|resorts?|coffee|host|prep|portfolio|dept|department|club|church|airlines?|airways|logistics|engineering|construction|builders?|infra\w*|edu\w*|edtech|games?|gaming|entertainment|"
    r"analytics|innovations?|enterprises?|associates|the|and|of|by|for)\b|[&+|/@\d]|\.\w", re.I)


def is_person(name: str) -> bool:
    """'Krishnan Doyle' or 'Tamer Omar, MBA, PMP', not 'Eames Consulting'."""
    n = re.split(r",|\(|\s-\s", (name or "").strip())[0].strip()
    credential = bool(re.search(r",\s*\(?(?:mba|pmp|phd|cissp|ph\.d|cpa|assoc|sphr|shrm)", name or "", re.I))
    n = re.sub(r"^(?:dr|mr|mrs|ms|prof|ca)\.?\s*", "", n, flags=re.I)
    words = n.replace(".", " ").split()
    if not 2 <= len(words) <= 4 or _COMPANY_WORD.search(n):
        return False
    return credential or all(re.fullmatch(r"[^\W\d_](?:[^\W\d_]|['’-])*", w) for w in words)


# ---------------------------------------------------------------- core software, data and AI

_CORE = re.compile(
    r"\b(?:software|full[- ]?stack|front[- ]?end|back[- ]?end|web|mobile|android|ios|react(?:[ .]?js| native)?|angular|vue|"
    r"node(?:\.?js)?|java|python|golang|go|ruby|rails|php|\.net|dotnet|javascript|typescript|flutter|kotlin|swift|rust|scala|"
    r"mern|mean|django|laravel|product|founding|platform|cloud|dev ?ops|devsecops|site reliability|reliability|infrastructure|"
    r"data|machine learning|ml|ai|genai|generative ai|agentic|llm|nlp|deep learning|computer vision|mlops|analytics|etl|big data|"
    r"api|application|applications|systems software|security|cyber ?security|qa|automation|sdet|blockchain|game|"
    r"artificial intelligence|ai/ml|ml/ai|research|c\+\+|c#)\b"
    r"[\w ,/&.+()#-]{0,40}?\b(?:engineers?|developers?|programmers?|scientists?|engineering|interns?|internship|sde|swe|dev)\b|"
    r"\b(?:sde|swe|sre|sdet|mlops|devops|programmer|software development|member of technical staff|mts|data analyst)\b|"
    r"\bdevelopers?\b|\bforward deployed\b|\bapplied scientist\b|\btech(?:nical)? lead\b|\b(?:software)?entwickler\w*|\bd[ée]veloppeu\w+|"
    r"\bdesarrollador\w*|\bdesenvolvedor\w*|\bprogramador\w*|\b(?:engenheir[oa]|ingenier[oa])\b.{0,8}\b(?:software|dados|datos)|"
    r"\bsoftware engineering\b|\b(?:engineer|engineering)\b[\w ,/&()-]{0,12}\b(?:software|backend|frontend|"
    r"full ?stack|data|machine learning|ml|ai|platform|infrastructure|devops)\b", re.I)
_NICHE = re.compile(
    r"\b(?:sap|abap|salesforce|servicenow|oracle|pega|guidewire|outsystems|mainframe|cobol|sharepoint|dynamics|power ?platform|"
    r"amazon connect|peoplesoft|workday|netsuite|odoo|appian|mendix|murex|temenos|avaloq|vb6|as400|plc|scada|"
    r"content developer|curriculum developer|business developer|real estate developer|training|instructional|"
    r"manager|director|head|vp|architect|consultant|support|expert|evaluat\w+|annotat\w+|trainer|"
    r"hardware|embedded|firmware|fpga|asic|rtl|vlsi|silicon|physical design|verification|analog|rf|"
    r"data ?cent(?:er|re)|data entry|product (?:design|support|quality|safety) engineer|product development engineer|web designer)\b", re.I)


def rank_of(title: str, field: str, listed: bool) -> int:
    if not listed and not good_title(title):
        return UNLISTED
    if listed and (len(title) < 2 or (_VAGUE.match(title) and not _VAGUE_OK.match(title) and len(title.split()) < 3
                                      and not _HAS_ROLE.search(title))):
        return UNLISTED
    if field == fields.TECH and _CORE.search(title) and not _NICHE.search(title):
        return CORE
    return REST


# ---------------------------------------------------------------- the same opening in many cities

def group_key(company: str, title: str) -> str:
    from sonar import ai
    from sonar.markets import ALL_CITIES

    co = ai.normalise_company(company)
    if not co:
        return ""
    t = (title or "").lower()
    t = re.sub(r"\s+[-–—|]\s+[a-z .'/]+,\s*[a-z]{2}(?:,\s*(?:us|usa|united states))?\s*$", "", t)  # "- Santa Clara, CA, USA"
    parts = re.split(r"\s+[-–—|]\s+|,\s+|\s*\(", t)
    cities = {c.lower() for c in ALL_CITIES}
    kept = [parts[0]] + [p for p in (x.strip(" )") for x in parts[1:])
                         if p and p not in cities and p not in _PLACES and not re.fullmatch(r"[a-z .]+ [a-z]{2}", p)]
    key = re.sub(r"[^a-z0-9+#]+", "", " ".join(kept))
    return f"{co}|{key}"[:300] if key else ""


_PLACES = {"remote", "hybrid", "onsite", "on-site", "us", "usa", "united states", "uk", "india", "emea", "apac", "europe",
           "canada", "germany", "france", "spain", "poland", "ireland", "nyc", "bangalore", "sf", "east", "west", "central"}


# ---------------------------------------------------------------- pay

_PAY = re.compile(r"([$£€])\s?(\d{2,3}(?:,\d{3})|\d{2,3}(?:\.\d)?\s?k)(?:\.\d\d)?\s*(?:USD|EUR|GBP|CAD)?\s*(?:-|–|—|to|and)\s*"
                  r"(?:[$£€])?\s?(\d{2,3}(?:,\d{3})|\d{2,3}(?:\.\d)?\s?k)\b", re.I)


def pay_from_text(text: str) -> str:
    """The yearly range a career page writes in its description ('$176,000 - $231,000'), or ''."""
    def num(x: str) -> int:
        x = x.lower().replace(",", "").strip()
        return int(float(x[:-1]) * 1000) if x.endswith("k") else int(x)

    for m in _PAY.finditer(text or ""):
        low, high = num(m[2]), num(m[3])
        if 25_000 <= low < high <= 900_000 and high <= low * 3:
            return f"{m[1]}{low:,} – {m[1]}{high:,}"
    return ""


# ---------------------------------------------------------------- one job

def work_out(title: str, company: str, raw_text: str, *, listed: bool, poster_name: str = "", summary: str = "",
             role_category: str = "", level: str = "", min_years: Optional[int] = None, pay: str = "") -> dict:
    if listed:
        t = clean_listed(title)
    else:
        t = clean_social(title, company)
        if not good_title(t):
            t = title_from_text(raw_text, company) or (title if _VAGUE.match(title or "") else t)
        company = (re.split(r"[\n\r]", company.strip())[0]).strip() if company else ""
        if company and is_person(company) and (company.strip().lower() == (poster_name or "").strip().lower()
                                               or re.search(r",\s*\(?(?:mba|pmp|phd)", company, re.I)):
            company = ""
        if company.lower() in ("unknown", "n/a", "none", "remote", "confidential", "gmail", "direct hire", "a company") \
                or company.lower().endswith(".bsky.social"):
            company = ""
    company = company_name(company)
    t = (t or title or "Open role")[:300]
    field = fields.classify(t, raw_text or summary or "", role_category or "")
    return {
        "title": t, "company": company, "field": field,
        "rank": rank_of(t, field, listed),
        "exp_years": years_needed(t, level or "", min_years),
        "group_key": group_key(company, t),
        "visa": visa.offers(raw_text, t),
        "h1b": h1b.approved(company),
        "salary_range": pay or (pay_from_text(raw_text) if listed else ""),
        "quality_v": VERSION,
    }


_POSTS = ("linkedin", "x", "bluesky", "hn")


def _listed(is_hidden, source: str) -> bool:
    return is_hidden is False or (source or "linkedin") not in _POSTS


def _open_to(known, remote, location, source, title, raw_text, market) -> list[str]:
    """known: a feed's own full list of countries, kept over the few its location text names."""
    found = eligibility.open_to(remote=bool(remote), location=location or "", source=source or "", title=title or "",
                                text=raw_text or "", market=market or "")
    return list(known) if known and source == "himalayas" and len(known) > len(found) and "*" not in (*known, *found) else found


def for_dict(job: dict) -> dict:
    """A job about to be saved (sonar.ingest.save_job)."""
    return {**job, "open_to": _open_to(job.get("open_to"), job.get("remote"), job.get("location"), job.get("source"),
                                       job.get("title"), job.get("raw_text"), job.get("market")),
            **work_out(job.get("title", ""), job.get("company", "") or "", job.get("raw_text", "") or "",
                              listed=_listed(job.get("is_hidden"), job.get("source", "")), poster_name=job.get("poster_name", "") or "",
                              summary=job.get("summary", "") or "", role_category=job.get("role_category", "") or "",
                              level=job.get("level", "") or "", min_years=job.get("min_years"),
                              pay=job.get("salary_range", "") or "")}


def apply(job) -> None:
    """A stored job, in place."""
    open_to = _open_to(job.open_to, job.remote, job.location, job.source, job.title, job.raw_text, job.market)
    if list(job.open_to or []) != open_to:
        job.open_to = open_to
    for k, v in work_out(job.title or "", job.company or "", job.raw_text or "", listed=_listed(job.is_hidden, job.source),
                         poster_name=job.poster_name or "", summary=job.summary or "",
                         role_category=job.role_category or "", level=job.level or "", min_years=job.min_years,
                         pay=job.salary_range or "").items():
        if getattr(job, k) != v:
            setattr(job, k, v)


def mark_repeats(s, keys) -> None:
    """Of the jobs sharing a group key in the last 90 days, only the newest shows on mixed lists."""
    from sqlalchemy import text

    keys = sorted({k for k in keys if k})
    if not keys:
        return
    s.execute(text("""
        UPDATE jobs j SET is_repeat = r.rep
        FROM (SELECT id, row_number() OVER (PARTITION BY group_key ORDER BY (rank = 0), posted_at DESC, id) > 1 AS rep
              FROM jobs WHERE group_key = ANY(:keys) AND posted_at > now() - interval '90 days') r
        WHERE j.id = r.id AND j.is_repeat IS DISTINCT FROM r.rep"""), {"keys": keys})


_PARTS = r"(south|east|west|north)[- ]?(east)?(ern)? (asia|africa)"
_REREAD = (rf"{_PARTS}|any country|anywhere in the world|(open to|hire) [\w ]{{0,30}}(worldwide|globally)|must be (based|located|residing)|"
           r"open to [\w ]{0,30}(candidates|applicants)|remote anywhere|locations? *: *(fully |100% )?remote *\(")


def place_remote(s) -> dict[str, int]:
    """Read again who may apply to the stored remote jobs that don't say, or whose words the newest rules in
    sonar.eligibility read differently. Much less work than a new VERSION, which reworks every job."""
    from sqlalchemy import or_, select, update

    from sonar.models import Job

    rows = s.execute(select(Job.id, Job.open_to, Job.remote, Job.location, Job.source, Job.title, Job.raw_text, Job.market)
                     .where(Job.remote.is_(True), or_(Job.open_to == [], Job.location.op("~*")(_PARTS), Job.raw_text.op("~*")(_REREAD)))).all()
    found = [{"id": r.id, "open_to": o} for r in rows if (o := _open_to(r.open_to, *r[2:])) != list(r.open_to or [])]
    if found:
        s.execute(update(Job), found)
    return {"read": len(rows), "placed": len(found)}


def backfill(s, limit: int = 3000) -> int:
    """Rework stored jobs from an older VERSION, newest first. Returns how many were done."""
    from sqlalchemy import select

    from sonar.models import Job

    rows = s.scalars(select(Job).where(Job.quality_v != VERSION).order_by(Job.posted_at.desc()).limit(limit)).all()
    for j in rows:
        apply(j)
    s.flush()
    mark_repeats(s, [j.group_key for j in rows])
    return len(rows)

"""Job fields: is a job Tech, or one of everything else (sales, marketing, ops, finance, HR...)?

One function decides it, `classify(title, text, role_category)`, from the title first and
the description when the title alone can't tell ("Manager", "Consultant", "Project Lead").
It drives the Tech / Other filter on /jobs, the choice on the profile, and which Telegram
channel a job goes to. The stored answer lives in Job.field ('tech' | 'other'); `backfill`
fills it for jobs saved before it was known.

Traps it gets right on purpose: "Sales Engineer", "Presales", "Solutions Consultant",
"Technical Recruiter", "Business Analyst" and "Account Manager" are NOT tech; "Product
Manager" IS; a bare "Manager" follows the description (Engineering Manager vs Store Manager).
"""

from __future__ import annotations

import re

TECH, OTHER = "tech", "other"
LABELS = {TECH: "Tech jobs", OTHER: "Sales, ops, finance & more"}

# Role categories that lean tech when the title can't decide (sonar.ai.ROLE_CATEGORIES).
TECH_CATEGORIES = {"software", "data", "product", "design"}
_TECH_CATEGORIES = TECH_CATEGORIES


def _re(*parts: str) -> re.Pattern:
    return re.compile(r"(?<![\w+#.])(?:" + "|".join(parts) + r")(?![\w+#])", re.I)


# The named traps: never tech, even next to an engineering word.
_HARD_NOT_TECH = _re(
    r"sales (?:solutions? )?(?:engineer|architect|executive|manager|representative|associate|lead|specialist|"
    r"consultant|development|director|head|officer|intern|trainee|coordinator|analyst)",
    r"pre[- ]?sales", r"solutions? consultant", r"solutions? engineer", r"customer engineer",
    r"recruit(?:er|ers|ing|ment)", r"talent acquisition", r"business analyst", r"business developer",
    r"account (?:manager|executive|director|lead|management)", r"business development", r"marketing",
    r"customer success",
)

# Never tech either, unless an unmistakable engineering title sits beside the word.
_NOT_TECH = _re(
    r"sales", r"inside sales", r"bdr", r"sdr", r"sourcer", r"talent partner",
    r"account (?:strategist|specialist)", r"key account", r"relationship manager", r"client success",
    r"customer service", r"customer support", r"customer care", r"customer experience", r"call cent(?:er|re)",
    r"telecaller", r"tele ?sales", r"brand", r"seo", r"social media", r"community manager", r"public relations",
    r"copywriter", r"content (?:writer|creator|strategist|manager|marketing|editor|specialist|lead|moderator)",
    r"writer", r"editor", r"journalist", r"video editor", r"graphic designer", r"fashion designer",
    r"interior designer", r"accountant", r"accounts? (?:executive|assistant|officer|payable|receivable)",
    r"finance", r"financial", r"audit(?:or)?", r"tax", r"payroll", r"treasury", r"controller",
    r"bookkeep(?:er|ing)", r"chartered accountant", r"human resources?", r"hr", r"hrbp",
    r"people (?:partner|operations|ops|manager)", r"learning (?:and|&) development", r"legal", r"lawyer",
    r"counsel", r"paralegal", r"compliance", r"company secretary", r"data entry", r"back office",
    r"office (?:assistant|administrator|manager|coordinator|boy)", r"receptionist", r"front desk",
    r"executive assistant", r"personal assistant", r"admin(?:istrative)? (?:assistant|executive|officer)",
    r"store manager", r"retail", r"merchandis(?:er|ing)", r"cashier", r"delivery (?:executive|partner|boy)",
    r"warehouse", r"logistics", r"supply chain", r"procurement", r"purchase", r"buyer", r"fleet",
    r"teacher", r"teaching", r"tutor", r"faculty", r"professor", r"lecturer", r"counsell?or", r"trainer",
    r"nurse", r"doctor", r"pharmac(?:ist|y)", r"medical (?:representative|officer|coding|coder)",
    r"physiotherapist", r"chef", r"cook", r"driver", r"security guard", r"housekeeping",
    r"growth (?:manager|lead|marketer|associate|hacker|specialist)", r"head of growth", r"partnerships?",
    r"alliances?", r"investment", r"investor relations", r"venture", r"private equity", r"equity research",
    r"credit analyst", r"underwriter", r"insurance", r"banking", r"loan", r"collections?",
    r"chief of staff", r"founder'?s office", r"strategy (?:and|&) operations", r"bizops", r"operations", r"ops",
    r"business (?:associate|executive|manager|head|lead|consultant|operations|partner)",
    r"management consultant", r"strategy (?:consultant|manager|associate|analyst)",
    r"events?", r"hospitality", r"travel", r"real estate", r"property",
    r"mechanical", r"civil", r"electrical", r"chemical", r"structural", r"site engineer",
    r"field (?:service )?engineer", r"service engineer", r"maintenance", r"production engineer",
    r"process engineer", r"manufacturing", r"piping", r"hvac", r"mep", r"instrumentation", r"automobile",
    r"mining", r"petroleum", r"planning engineer", r"estimation engineer", r"quantity surveyor",
    r"ai (?:trainer|tutor)", r"annotat(?:or|ion)", r"technical writer", r"documentation specialist",
    r"data contributor", r"contributor", r"evaluator", r"rater", r"transcription(?:ist)?", r"voice actor",
    r"category manager", r"clinical", r"medical", r"patient",
)

# Plainly an engineering/data/product title, even if a business word sits beside it
# ("Software Engineer, Payments & Finance", "Backend Developer - Sales Platform").
_STRONG_TECH = _re(
    r"software (?:engineer|developer|development engineer)", r"back[- ]?end", r"front[- ]?end", r"full[- ]?stack",
    r"data (?:engineer|scientist|analyst)", r"ml engineer", r"ai engineer", r"machine learning", r"dev ?ops",
    r"sre", r"sdet", r"qa", r"test engineer", r"product manager", r"product designer", r"engineering manager",
    r"android", r"ios", r"mobile (?:engineer|developer)", r"developer", r"platform engineer", r"cloud engineer",
    r"security engineer", r"network engineer", r"systems engineer", r"embedded", r"firmware",
    r"(?:it|network|security|cloud) operations", r"sap", r"abap", r"servicenow",
    r"oracle (?:fusion|epm|cloud|ebs|apps|developer|dba|consultant|technical)",
)

# Tech, decided from the title alone.
_TECH = _re(
    # engineering
    r"software", r"sde", r"sdet", r"swe", r"developer", r"programmer", r"coder", r"full[- ]?stack",
    r"back[- ]?end", r"front[- ]?end", r"web (?:engineer|developer|designer)", r"mobile", r"android", r"ios",
    r"flutter", r"react(?: native)?", r"node(?:\.?js)?", r"angular", r"vue(?:\.?js)?", r"java", r"python",
    r"golang", r"rust", r"ruby", r"rails", r"php", r"\.net", r"dotnet", r"c\+\+", r"c#", r"scala", r"kotlin",
    r"swift", r"javascript", r"typescript", r"django", r"laravel",
    # the same jobs in Spanish, Portuguese, French and German
    r"desarrollador(?:a|\(a\)|/a)?", r"desenvolvedor(?:a|\(a\)|/a)?", r"programador(?:a)?", r"d[ée]veloppeu(?:r|se)",
    r"(?:software)?entwickler(?:in)?", r"ingenier[oa] de (?:software|datos)", r"engenheir[oa] de (?:software|dados)",
    r"dart",
    r"dev ?ops", r"devsecops", r"sre", r"site reliability", r"cloud", r"platform engineer(?:ing)?",
    r"infrastructure", r"infra", r"kubernetes", r"aws", r"azure", r"gcp", r"linux", r"unix",
    r"security engineer", r"cyber ?security", r"information security", r"infosec", r"application security",
    r"appsec", r"penetration tester", r"pentester", r"soc analyst", r"security analyst", r"security architect",
    r"embedded", r"firmware", r"hardware", r"vlsi", r"asic", r"fpga", r"rtl", r"soc design", r"chip",
    r"silicon", r"design verification", r"verification engineer", r"physical design", r"analog (?:design|layout)",
    r"semiconductor", r"electronics",
    r"network engineer", r"network administrator", r"system administrator", r"systems? engineer", r"sysadmin",
    r"database administrator", r"dba", r"desktop support", r"helpdesk", r"help desk",
    r"it (?:support|engineer|administrator|admin|manager|analyst|specialist|executive|infrastructure|"
    r"operations|technician|officer|lead|consultant|project manager|head|director)",
    r"technical support engineer", r"support engineer", r"noc engineer",
    r"qa", r"quality assurance", r"tester", r"test (?:engineer|analyst|automation|lead|architect|manager)",
    r"automation (?:engineer|tester|test)", r"performance engineer",
    # data and AI
    r"data (?:scientist|science|engineer|engineering|analyst|analytics|architect|platform|infrastructure)",
    r"machine learning", r"ml", r"mlops", r"ai", r"artificial intelligence", r"deep learning", r"nlp",
    r"computer vision", r"llm", r"genai", r"gen ai", r"generative ai", r"analytics engineer",
    r"bi (?:developer|engineer|analyst)", r"business intelligence", r"power bi", r"tableau", r"etl",
    r"big data", r"research scientist", r"applied scientist", r"product analyst", r"quant(?:itative)? developer",
    # product, design, leadership
    r"product manager", r"product owner", r"product management", r"product lead", r"head of product",
    r"technical program manager", r"tpm", r"technical project manager", r"scrum master", r"agile coach",
    r"ui", r"ux", r"ui/ux", r"product designer", r"product design", r"ux design(?:er)?", r"ui design(?:er)?",
    r"interaction designer", r"user researcher", r"ux researcher",
    r"engineering manager", r"engineering lead", r"tech lead", r"technical lead",
    r"architect", r"cto", r"chief technology officer", r"chief technical officer", r"chief product officer",
    r"vp(?: of)? engineering", r"vice president(?: of)? engineering", r"director(?: of)? engineering",
    r"head of (?:engineering|technology|tech|data|ai|ml|platform|infrastructure|design|security|it)",
    r"(?:vp|director|head)(?: of)? (?:technology|data|ai|platform|infrastructure)",
    r"member of technical staff", r"mts", r"founding engineer", r"staff engineer", r"principal engineer",
    r"sap", r"abap", r"salesforce (?:developer|engineer|architect|admin|administrator|consultant)",
    r"servicenow", r"oracle (?:developer|dba|consultant|apps)", r"erp (?:developer|consultant)",
    r"technical consultant", r"blockchain", r"web3", r"smart contract", r"game developer", r"unity", r"unreal",
    r"robotics", r"computer science",
)

# Engineering of physical things: cars, planes, power, cables, buildings. Not what someone browsing
# tech jobs is after, even with "systems", "test" or "hardware" in the title...
_PHYSICAL = _re(
    r"e-?axles?", r"axles?", r"powertrain", r"drivetrain", r"brak(?:e|ing)", r"chassis", r"vehicle", r"automotive", r"engine",
    r"transmission", r"battery", r"batteries", r"inverters?", r"motors?", r"e-?drive", r"ev", r"hev", r"nvh", r"adas calibration",
    r"avionics", r"aerospace", r"aircraft", r"aviation", r"flight", r"propulsion", r"spacecraft", r"satellites?", r"payload", r"gnc",
    r"power electronics", r"high voltage", r"substation", r"switchgear", r"transformers?", r"solar", r"wind", r"turbines?",
    r"fib(?:er|re)", r"splic(?:er|ing)", r"cabl(?:e|ing)", r"wiring", r"harness", r"telecom rigger", r"tower",
    r"mechanical", r"civil", r"electrical", r"structural", r"thermal", r"optical", r"rf", r"hydraulics?", r"pneumatics?",
    r"validation engineer", r"functional? safety", r"commissioning", r"field", r"technicians?", r"construction",
    r"qa/qc", r"qc", r"inspector", r"inspection", r"welding", r"cad", r"bim", r"tekla", r"drafting", r"drafter",
    r"process", r"production", r"plant", r"materials?", r"biomedical", r"medical devices?", r"pharma\w*", r"gmp",
    r"mbom", r"ebom", r"homologation", r"calibration", r"packaging", r"tooling", r"injection mou?lding", r"cnc", r"hcc",
    r"instrument cluster", r"pcba?", r"rail(?:way)?", r"signalling", r"marine", r"oil", r"gas", r"nuclear", r"lab",
)
# ...unless the work is plainly software, data or IT ("Avionics Software Engineer", "IT Field Technician").
_SOFTWARE = _re(
    r"software", r"developers?", r"programmer", r"sde", r"swe", r"sdet", r"full[- ]?stack", r"back[- ]?end", r"front[- ]?end",
    r"data (?:engineer|scientist|science|analyst|architect|platform)", r"machine learning", r"ml", r"ai", r"computer vision",
    r"dev ?ops", r"devsecops", r"sre", r"site reliability", r"cloud", r"platform engineer", r"embedded", r"firmware", r"vlsi", r"asic",
    r"fpga", r"rtl", r"cyber ?security", r"security engineer", r"network engineer", r"product (?:manager|designer|owner)",
    r"ui", r"ux", r"ui/ux", r"python", r"java", r"javascript", r"react", r"android", r"ios", r"sap", r"it", r"desktop support",
)

# "Engineer" with no other word, or only level words ("Senior Engineer II"), means software in practice.
_ENGINEER = _re(r"engineer", r"engineers", r"engineering")
_BUILDING_ARCHITECT = _re(r"landscape architect", r"interior architect", r"architectural", r"project architect",
                          r"site architect")
_LEVEL_WORDS = re.compile(r"\b(?:senior|sr|junior|jr|lead|staff|principal|associate|founding|i{1,3}|iv|v|l\d|"
                          r"level|grade)\b|[^a-z ]", re.I)

# Words in the description that say what kind of work it is.
_TECH_WORDS = _re(
    r"software", r"coding", r"programming", r"codebase", r"python", r"java", r"javascript", r"typescript",
    r"react", r"node\.?js", r"golang", r"kubernetes", r"docker", r"microservices", r"apis?", r"backend",
    r"frontend", r"full[- ]stack", r"aws", r"azure", r"gcp", r"ci/cd", r"devops", r"git", r"github",
    r"machine learning", r"deep learning", r"data pipelines?", r"etl", r"spark", r"sql", r"engineering team",
    r"engineers", r"developers", r"tech stack", r"system design", r"scalable", r"distributed systems",
    r"linux", r"embedded", r"firmware", r"verilog", r"saas", r"product roadmap", r"sprints?", r"jira",
    r"figma", r"user research", r"cloud", r"llms?", r"ai/ml", r"data science", r"algorithms?", r"debugging",
)
_OTHER_WORDS = _re(
    r"sales", r"revenue", r"quota", r"targets?", r"cold call(?:ing|s)?", r"lead generation", r"leads",
    r"crm", r"negotiation", r"closing", r"clients?", r"customers?", r"marketing", r"campaigns?", r"brand",
    r"stores?", r"retail", r"footfall", r"inventory", r"warehouse", r"logistics", r"dispatch", r"vendors?",
    r"accounts", r"accounting", r"invoices?", r"gst", r"tally", r"payroll", r"recruitment", r"hiring targets",
    r"field (?:work|visits?)", r"travel", r"communication skills", r"b2b", r"b2c",
    r"business development", r"partnerships", r"operations", r"budget", r"p&l",
    r"construction", r"site visits?", r"manufacturing", r"plant", r"patients?", r"ms excel",
)


def _clean(title: str) -> str:
    t = re.sub(r"^(?:[A-Z]{2,5}_)+", "", (title or "").strip())  # career-site codes: IN_RBIN_Senior Manager
    return re.sub(r"[_|]+", " ", t)


def _context(text: str, role_category: str) -> str:
    """Decide from the description: clearly more tech words than business words wins."""
    body = (text or "")[:4000]
    tech = len(_TECH_WORDS.findall(body))
    other = len(_OTHER_WORDS.findall(body))
    if role_category in _TECH_CATEGORIES:  # the AI's guess: a nudge, not the answer
        tech += 2
    elif role_category and role_category != "other":
        other += 2
    return TECH if tech >= 3 and tech > other * 1.2 else OTHER


def classify(title: str, text: str = "", role_category: str = "") -> str:
    """'tech' or 'other' for a job, from its title, description and the extracted role category."""
    t = _clean(title)
    if not t.strip():
        return _context(text, role_category)
    if _HARD_NOT_TECH.search(t):
        return OTHER
    if _PHYSICAL.search(t) and not _SOFTWARE.search(t):
        return OTHER
    if _NOT_TECH.search(t):
        # "Salesforce Developer" never gets here: "sales" must be a whole word.
        return TECH if _STRONG_TECH.search(t) else OTHER
    if _TECH.search(t):
        return OTHER if _BUILDING_ARCHITECT.search(t) else TECH
    if _ENGINEER.search(t) and not _LEVEL_WORDS.sub(" ", _ENGINEER.sub(" ", t)).strip():
        return TECH
    return _context(text, role_category)


def is_tech(title: str, text: str = "", role_category: str = "") -> bool:
    return classify(title, text, role_category) == TECH


def of_job(job) -> str:
    """The stored field, or worked out now for a job saved before it was known.
    Re-checks unmistakable non-tech titles so stale DB rows (e.g. 'Teaching and Non-Teaching Positions'
    stored before a classifier rule update) cannot masquerade as tech."""
    title = _clean(job.title or "")
    if title and (_HARD_NOT_TECH.search(title) or (_PHYSICAL.search(title) and not _SOFTWARE.search(title)) or (_NOT_TECH.search(title) and not _STRONG_TECH.search(title))):
        return OTHER
    return getattr(job, "field", "") or classify(job.title or "", job.raw_text or job.summary or "",
                                                 job.role_category or "")


def backfill(s, limit: int = 5000) -> int:
    """Fill Job.field for jobs that don't have one yet (new posts, and every job once after deploy)."""
    from sqlalchemy import select

    from sonar.models import Job

    rows = s.scalars(select(Job).where(Job.field == "").order_by(Job.posted_at.desc()).limit(limit)).all()
    for j in rows:
        j.field = classify(j.title or "", j.raw_text or j.summary or "", j.role_category or "")
    return len(rows)

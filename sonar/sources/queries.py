"""Search queries for hidden jobs: hiring posts by people, not portal listings.

Covers every role group across India, the United States, UK/Europe, and Global Remote,
for both early-career and experienced roles. Each query is run through Google News RSS
restricted to linkedin.com/posts.
"""

INDIA_CITIES = ["bengaluru OR bangalore", "mumbai", "delhi OR gurgaon OR noida", "hyderabad", "pune", "chennai"]
CITIES = INDIA_CITIES  # kept for callers expecting CITIES
# Single-phrase US hubs (avoid ORing multiple quoted phrases so Google News honors when:).
US_HUBS = ["\"san francisco\"", "\"bay area\"", "\"new york\"", "nyc", "seattle", "austin", "boston", "chicago", "\"los angeles\""]
US_EMAIL_PHRASES = ['"email me"', '"send your resume"', '"dm me"', '"founders@"', '"jobs@"']
EUROPE_HUBS = ["london", "berlin OR munich", "amsterdam OR dublin OR paris"]

ROLE_GROUPS = [
    "(sde OR developer OR engineer)",
    "(\"data analyst\" OR \"business analyst\" OR \"data science\")",
    "(\"product analyst\" OR \"associate product manager\" OR \"product intern\")",
    "(marketing OR growth OR \"social media\" OR content)",
    "(\"founder's office\" OR \"founders office\" OR strategy OR operations)",
    "(design OR \"ui/ux\" OR \"product designer\")",
    "(finance OR \"investment banking\" OR consulting OR \"chartered accountant\")",
    "(sales OR \"business development\" OR bd)",
]

GLOBAL_ROLES = [
    "(software OR backend OR frontend OR fullstack OR \"ml engineer\" OR \"ai engineer\")",
    "(\"product manager\" OR \"product designer\" OR \"data scientist\" OR \"data engineer\")",
    "(growth OR marketing OR sales OR \"founding engineer\")",
]

# Posts for people with work experience say how much they want, or ask for immediate joiners.
EXPERIENCED_WORDS = ("(\"years of experience\" OR \"yrs of experience\" OR \"years experience\" OR experienced "
                     "OR \"immediate joiner\" OR \"immediate joiners\" OR senior OR lead)")

# Phrases hiring posts use when they want the resume by email. Google News drops the when:
# window (and returns years-old posts) once a query ORs several quoted phrases together, so
# each phrase gets a query of its own. Checked 7 Dec 2026: every one returns fresh posts.
EMAIL_PHRASES = ['"cv to"', '"resume to"', '"send your cv"', '"send your resume"', '"share your cv"',
                 '"share your resume"', '"interested candidates" email', "resume gmail.com"]


def email_queries(site: str, window: str) -> list[str]:
    qs = [f"{site} hiring {phrase} when:{window}" for phrase in EMAIL_PHRASES]
    qs += [f"{site} hiring {roles} resume gmail.com when:{window}" for roles in ROLE_GROUPS]
    return qs

STUDENT_WORDS = "(intern OR internship OR fresher OR \"freshers\" OR \"2025 batch\" OR \"2026 batch\" OR \"graduate\")"
EARLY_GLOBAL = "(intern OR internship OR \"new grad\" OR \"entry level\" OR junior OR graduate)"


def linkedin_queries(window: str = "1d", abroad: bool = True) -> list[str]:
    qs = []
    # India
    for roles in ROLE_GROUPS:
        qs.append(f"site:linkedin.com/posts hiring {roles} {STUDENT_WORDS} india when:{window}")
    for city in INDIA_CITIES:
        qs.append(f"site:linkedin.com/posts hiring ({city}) {STUDENT_WORDS} when:{window}")
    qs.append(f"site:linkedin.com/posts \"we're hiring\" remote {STUDENT_WORDS} when:{window}")
    for roles in ROLE_GROUPS:
        qs.append(f"site:linkedin.com/posts hiring {roles} {EXPERIENCED_WORDS} india when:{window}")
    qs.append(f"site:linkedin.com/posts \"we're hiring\" remote {EXPERIENCED_WORDS} india when:{window}")
    qs.append(f"site:linkedin.com/posts \"off campus\" (drive OR hiring) 2026 when:{window}")
    # Posts that ask for the resume by email: the only jobs auto-apply can send to.
    qs += email_queries("site:linkedin.com/posts", window)
    if not abroad:
        return qs
    # United States & UK/Europe & Global Remote
    for hub in US_HUBS:
        qs.append(f"site:linkedin.com/posts \"we're hiring\" {hub} (engineer OR product OR design OR data) when:{window}")
    for hub in ("\"san francisco\"", "nyc", "seattle", "austin", "boston"):
        qs.append(f"site:linkedin.com/posts hiring {hub} \"send your resume\" when:{window}")
    for phrase in US_EMAIL_PHRASES:
        qs.append(f"site:linkedin.com/posts hiring {phrase} (usa OR nyc OR seattle OR austin OR boston) when:{window}")
    qs += [
        f"site:linkedin.com/posts hiring \"new grad\" (engineer OR software OR data OR product) when:{window}",
        f"site:linkedin.com/posts hiring \"founding engineer\" (\"san francisco\" OR nyc OR remote) when:{window}",
        f"site:linkedin.com/posts hiring \"entry level\" (software OR data OR product) usa when:{window}",
        f"site:linkedin.com/posts hiring \"y combinator\" (engineer OR designer OR product) when:{window}",
        f"site:linkedin.com/posts hiring \"seed stage\" (engineer OR designer OR growth) when:{window}",
    ]
    for hub in EUROPE_HUBS:
        qs.append(f"site:linkedin.com/posts \"we're hiring\" ({hub}) (engineer OR product OR design OR data) when:{window}")
    for roles in GLOBAL_ROLES:
        qs.append(f"site:linkedin.com/posts \"we're hiring\" remote {roles} when:{window}")
    qs.append(f"site:linkedin.com/posts \"we're hiring\" {EARLY_GLOBAL} (usa OR \"united states\" OR london OR remote) when:{window}")
    return qs


def referrer_queries(company: str, window: str = "90d") -> list[str]:
    c = company.replace('"', "").strip()
    return [
        f'site:linkedin.com/posts "{c}" ("happy to refer" OR "can refer" OR "refer you" OR "willing to refer" OR "DM for referral") when:{window}',
        f'site:linkedin.com/posts "{c}" ("referral" OR "referring") (hiring OR resume OR DM) when:{window}',
    ]


def x_queries(window: str = "2d") -> list[str]:
    """Hiring posts on x.com, found through Google News (no X API needed). Short queries only:
    long OR lists make Google ignore the when: window."""
    site = "site:x.com"
    qs = email_queries(site, window)
    # India
    qs += [f"{site} hiring ({city}) when:{window}" for city in INDIA_CITIES]
    qs += [
        f"{site} hiring (developer OR engineer) india when:{window}",
        f"{site} hiring (intern OR internship) india when:{window}",
        f"{site} hiring fresher india when:{window}",
        f"{site} hiring (designer OR \"product manager\") india when:{window}",
        f"{site} hiring (marketing OR sales) india when:{window}",
    ]
    # United States & YC / founder direct-email posts
    qs += [
        f'{site} hiring "san francisco" when:{window}',
        f'{site} hiring "new york" when:{window}',
        f"{site} hiring nyc when:{window}",
        f"{site} hiring seattle when:{window}",
        f"{site} hiring austin when:{window}",
        f"{site} hiring boston when:{window}",
        f'{site} hiring "founding engineer" when:{window}',
        f'{site} hiring "new grad" when:{window}',
        f'{site} hiring "email me" engineer when:{window}',
        f'{site} hiring "dm me" engineer when:{window}',
        f'{site} "we\'re hiring" (startup OR yc OR seed) engineer when:{window}',
        f'{site} "we\'re hiring" "us remote" when:{window}',
    ]
    return qs


X_QUERY = (
    "(hiring OR \"we're hiring\") (engineer OR intern OR fresher OR designer OR product) "
    "(india OR bengaluru OR mumbai OR \"san francisco\" OR nyc OR london OR berlin OR remote) "
    "-is:retweet -is:reply lang:en"
)

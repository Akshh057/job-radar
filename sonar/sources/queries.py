"""Search queries for hidden jobs: hiring posts by people, not portal listings.

Covers every role group across India, the United States, UK/Europe, and Global Remote,
for both early-career and experienced roles. Each query is run through Google News RSS
restricted to linkedin.com/posts.
"""

INDIA_CITIES = ["bengaluru OR bangalore", "mumbai", "delhi OR gurgaon OR noida", "hyderabad", "pune", "chennai"]
CITIES = INDIA_CITIES  # kept for callers expecting CITIES
US_HUBS = ["\"san francisco\" OR \"bay area\"", "\"new york\" OR nyc", "seattle OR austin OR boston"]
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

EMAIL_WORDS = ("(\"share your resume\" OR \"send your resume\" OR \"share your cv\" OR \"send your cv\" "
               "OR \"mail your resume\" OR \"email your resume\" OR \"drop your resume\" OR \"resume at\" OR \"cv at\")")

STUDENT_WORDS = "(intern OR internship OR fresher OR \"freshers\" OR \"2025 batch\" OR \"2026 batch\" OR \"graduate\")"
EARLY_GLOBAL = "(intern OR internship OR \"new grad\" OR \"entry level\" OR junior OR graduate)"


def linkedin_queries(window: str = "1d") -> list[str]:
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
    for roles in ROLE_GROUPS:
        qs.append(f"site:linkedin.com/posts hiring {roles} {EMAIL_WORDS} india when:{window}")
    for city in INDIA_CITIES:
        qs.append(f"site:linkedin.com/posts hiring ({city}) {EMAIL_WORDS} when:{window}")
    # United States & UK/Europe & Global Remote
    for hub in US_HUBS:
        qs.append(f"site:linkedin.com/posts \"we're hiring\" ({hub}) (engineer OR product OR design OR data) when:{window}")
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


X_QUERY = (
    "(hiring OR \"we're hiring\") (engineer OR intern OR fresher OR designer OR product) "
    "(india OR bengaluru OR mumbai OR \"san francisco\" OR nyc OR london OR berlin OR remote) "
    "-is:retweet -is:reply lang:en"
)

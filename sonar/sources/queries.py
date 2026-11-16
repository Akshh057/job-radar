"""Search queries for hidden jobs: hiring posts by people, not portal listings.

Broadened from v1 (software only) to every role students and freshers apply for.
Each query is run through Google News RSS restricted to linkedin.com/posts.
"""

CITIES = ["bengaluru OR bangalore", "mumbai", "delhi OR gurgaon OR noida", "hyderabad", "pune", "chennai"]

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

STUDENT_WORDS = "(intern OR internship OR fresher OR \"freshers\" OR \"2025 batch\" OR \"2026 batch\" OR \"graduate\")"


def linkedin_queries(window: str = "1d") -> list[str]:
    qs = []
    for roles in ROLE_GROUPS:
        qs.append(f"site:linkedin.com/posts hiring {roles} {STUDENT_WORDS} india when:{window}")
    for city in CITIES:
        qs.append(f"site:linkedin.com/posts hiring ({city}) {STUDENT_WORDS} when:{window}")
    qs.append(f"site:linkedin.com/posts \"we're hiring\" remote {STUDENT_WORDS} when:{window}")
    qs.append(f"site:linkedin.com/posts \"off campus\" (drive OR hiring) 2026 when:{window}")
    return qs


def referrer_queries(company: str, window: str = "30d") -> list[str]:
    c = company.replace('"', "")
    return [
        f"site:linkedin.com/posts \"{c}\" (\"happy to refer\" OR \"can refer\" OR \"referrals\" OR \"drop your resume\") when:{window}",
    ]


X_QUERY = (
    "(hiring OR \"we're hiring\") (intern OR internship OR fresher) "
    "(india OR bangalore OR bengaluru OR mumbai OR delhi OR gurgaon OR hyderabad OR pune OR remote) "
    "-is:retweet -is:reply lang:en"
)

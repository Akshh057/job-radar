"""Skills students can pick from on their profile.

A fixed list of common entry-level skills across the role categories, plus the skills
that actually appear most in recent job posts, so picks line up with what jobs ask for.
Matching compares lowercase strings, so everything here is lowercase.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonar.models import Job

# Most-asked first within each field. The pick list takes them round-robin across fields,
# so the first ones shown fit any student, not only engineers.
GROUPS = {
    "software": [
        "python", "java", "javascript", "sql", "c++", "react", "node.js", "typescript", "html", "css", "git",
        "data structures", "algorithms", "django", "flask", "spring boot", "express", "next.js", "mongodb",
        "postgresql", "mysql", "rest api", "aws", "docker", "kubernetes", "linux", "c", "go", "kotlin",
        "android", "flutter", "react native", "swift", "testing", "selenium",
    ],
    "data": [
        "excel", "power bi", "tableau", "pandas", "numpy", "statistics", "machine learning", "deep learning",
        "nlp", "data analysis", "data visualization", "r", "pytorch", "tensorflow", "scikit-learn",
        "generative ai", "llm", "prompt engineering", "spark", "etl", "google sheets",
    ],
    "product and design": [
        "figma", "ui design", "ux research", "wireframing", "prototyping", "product management", "jira",
        "adobe photoshop", "adobe illustrator", "canva", "video editing", "after effects",
    ],
    "marketing, content, growth": [
        "digital marketing", "seo", "social media marketing", "content writing", "copywriting",
        "google analytics", "google ads", "meta ads", "email marketing", "performance marketing",
        "market research", "branding", "public relations",
    ],
    "sales, business, ops, consulting": [
        "communication", "sales", "lead generation", "cold calling", "crm", "salesforce", "hubspot",
        "negotiation", "business development", "client relations", "operations", "supply chain",
        "project management", "presentation", "problem solving", "business analysis", "powerpoint",
    ],
    "finance, hr": [
        "financial modelling", "accounting", "tally", "valuation", "financial analysis", "gst", "recruitment",
        "talent acquisition", "hr operations", "payroll",
    ],
}


def _round_robin(groups: dict[str, list[str]]) -> list[str]:
    lists, out = list(groups.values()), []
    for i in range(max(map(len, lists))):
        out += [g[i] for g in lists if i < len(g) and g[i] not in out]
    return out


COMMON = _round_robin(GROUPS)


def popular(s: Session, limit: int = 120) -> list[str]:
    """Skills named most in job posts from the last 60 days."""
    since = datetime.now(timezone.utc) - timedelta(days=60)
    skill = func.lower(func.unnest(Job.skills)).label("skill")
    sub = select(skill).where(Job.posted_at >= since, Job.market == "india").subquery()
    rows = s.execute(select(sub.c.skill, func.count().label("n")).group_by(sub.c.skill)
                     .order_by(func.count().desc()).limit(limit)).all()
    return [r.skill.strip() for r in rows if r.skill and 1 < len(r.skill.strip()) <= 30]


# What someone in software or data is offered first, instead of cold calling and content writing.
TECH = ["python", "javascript", "typescript", "java", "go", "react", "node.js", "sql", "postgresql", "aws", "docker",
        "kubernetes", "terraform", "ci/cd", "graphql", "rest apis", "next.js", "django", "fastapi", "spring boot", "c++",
        "machine learning", "pytorch", "llms", "spark", "airflow", "pandas", "redis", "kafka", "gcp", "azure"]


def choices(s: Session, tech: bool = False) -> list[str]:
    """The pick list: common skills first (tech ones for tech people), then popular ones from real posts."""
    first = TECH + [x for x in COMMON if x not in TECH] if tech else COMMON
    seen = set(first)
    return first + [x for x in popular(s) if not (x in seen or seen.add(x))]

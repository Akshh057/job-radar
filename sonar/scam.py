"""Scam and authenticity check run on every job before it is saved.

A job that fails is dropped, never shown with a warning: students should not
have to judge this themselves. The checks are rules, not AI, so they cost
nothing and give the same answer every time; the AI extractor adds its own
signals on top (JobFields.scam_signals).
"""

from __future__ import annotations

import re

# Each rule: (reason shown in logs, compiled pattern).
_RULES: list[tuple[str, re.Pattern]] = [
    ("asks the candidate to pay", re.compile(
        r"\b(registration|joining|training|security|processing|onboarding|kit)\s+(fee|fees|charges?|deposit)\b"
        r"|\bpay\s+(rs\.?|inr|₹)\s*\d|\brefundable\s+(fee|deposit|amount)\b", re.I)),
    ("earn-from-home pitch", re.compile(
        r"\b(earn|income|make)\s+(rs\.?|inr|₹)?\s*\d[\d,]*\s*(k|\+)?\s*(per|/|a)\s*(day|daily|week)\b"
        r"|\bwork\s+from\s+(home|mobile)\b.{0,40}\b(earn|income|daily\s+payout)\b"
        r"|\b(daily|instant)\s+payout\b", re.I)),
    ("task / like-and-subscribe scheme", re.compile(
        r"\b(like|subscribe|rate|review)\s+(youtube|videos?|hotels?|products?)\b.{0,60}\b(earn|paid|payment)\b"
        r"|\bdata\s+entry\b.{0,40}\b(no\s+experience|earn|per\s+page)\b"
        r"|\b(captcha|copy\s*paste|form\s+filling)\s+(work|jobs?)\b", re.I)),
    ("guaranteed job", re.compile(r"\b(100%|guaranteed)\s+(job|placement|selection)\b", re.I)),
    ("money or crypto scheme", re.compile(
        r"\b(crypto|forex|binary\s+options|mlm|network\s+marketing|investment\s+plan)\b", re.I)),
    ("move to a private chat", re.compile(
        r"\b(contact|message|dm|text)\b.{0,30}\b(telegram|whatsapp)\b.{0,40}\b(earn|payment|salary\s+daily|task)\b", re.I)),
]

_FREE_MAIL = re.compile(r"@(gmail|yahoo|hotmail|outlook|rediffmail|ymail)\.", re.I)
_BIG_NAMES = re.compile(
    r"\b(google|microsoft|amazon|tcs|infosys|wipro|accenture|deloitte|ibm|flipkart|cognizant|"
    r"capgemini|hcl|meta|apple|oracle|kpmg|pwc|ey)\b", re.I)


# On an employer's own career page these words mean something else: "crypto" is the product (OKX, Nubank), and
# "refundable security deposit" is the employer warning people about fake recruiters (Red Bull).
_POSTS_ONLY = {"asks the candidate to pay", "money or crypto scheme"}


def scam_reasons(text: str, company: str = "", apply_email: str = "", career_page: bool = False) -> list[str]:
    """Reasons this post looks like a scam. Empty list means it passed."""
    reasons = [why for why, rx in _RULES if rx.search(text or "") and not (career_page and why in _POSTS_ONLY)]
    # A household-name company recruiting through a free webmail address is the
    # classic fake-offer pattern. Small startups using Gmail are normal, so only
    # flag it for big names.
    if apply_email and _FREE_MAIL.search(apply_email) and _BIG_NAMES.search(company or ""):
        reasons.append(f"{company} hiring through a personal webmail address")
    return reasons

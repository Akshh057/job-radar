"""What a job page tells Google about its job (schema.org JobPosting).

Google shows a job only when it knows where the job is and that it is still open. Until 31 Dec 2026 every job was
marked as ending 30 days after it was posted, open or not, and a place outside our own city list was left out, so
hundreds of thousands of open jobs were either "expired" or had no markup at all.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from sonar import eligibility

# Their open_until only means "seen on the employer's page this week"; it moves on every day the job stays up.
_ROLLING = (*eligibility._CAREER_PAGES, "yc")

_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California", "CO": "Colorado", "CT": "Connecticut",
    "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska",
    "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York", "NC": "North Carolina",
    "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island",
    "SC": "South Carolina", "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
_STATE_OF = {v.lower(): k for k, v in _STATES.items()}
_ALSO_COUNTRIES = {"IN", "DE", "CA", "ID", "IL", "CO", "AR"}  # India, Germany, Canada ... : only a US job's "IN" is Indiana
_PROVINCES = {"ON", "QC", "BC", "AB", "MB", "SK", "NS", "NB", "NL", "PE"}
_NOT_A_TOWN = re.compile(r"\b(?:remote|hybrid|on-?site|anywhere|various|multiple|flexible|worldwide|bundesweit|nationwide|locations?|home ?office)\b|\d{3,}", re.I)


def valid_through(job, now: Optional[datetime] = None) -> Optional[datetime]:
    """When the job closes, or closed. None when nobody has said: Google asks to leave the date out then."""
    now = now or datetime.now(timezone.utc)
    until = job.open_until
    if until and (until <= now or (job.source or "") not in _ROLLING):
        return until
    if until:
        return None
    return (job.posted_at or now) + timedelta(days=30)  # a hiring post: a month, as on our lists


def _place(text: str, market: str) -> Optional[dict]:
    """"Riverside, CA, United States" -> its address, or None when the country can't be told."""
    parts = [p.strip(" -/") for p in re.sub(r"\([^)]*\)|\|.*", "", text).split(",")]
    parts = [p for p in parts if p]
    if not parts:
        return None
    last, code, region = parts[-1], "", ""
    if last in _STATES and len(parts) > 1 and (market == "us" or market not in ("india", "europe") and last not in _ALSO_COUNTRIES):
        code, region = "us", last  # "Edgewater, MD"
    elif last.lower() in _STATE_OF and (last.lower() != "georgia" or market == "us"):
        code, region = "us", _STATE_OF[last.lower()]  # "Michigan", "Malibu, California"
    elif last in _PROVINCES and len(parts) > 1:
        code, region = "ca", last
    elif last.lower() in eligibility._CODE:
        code = eligibility._CODE[last.lower()]
        parts = parts[:-1]
        if len(parts) > 1:
            region = parts[-1]
    elif len(parts) == 1 and (hit := next((c for rx, c in eligibility._CITY_RES if rx.fullmatch(last)), "")):
        code = hit  # "Melbourne"
    elif market in ("india", "us"):
        code = {"india": "in", "us": "us"}[market]
    if not code:
        return None
    address = {"@type": "PostalAddress", "addressCountry": code.upper()}
    town = parts[0] if parts else ""
    if town and town != region and town.lower() not in _STATE_OF | eligibility._CODE and not _NOT_A_TOWN.search(town):
        address["addressLocality"] = town
    if region and not _NOT_A_TOWN.search(region):
        address["addressRegion"] = region
    return {"@type": "Place", "address": address}


def places(location: str, market: str = "") -> list[dict]:
    """Every place a location names, up to ten; none of them when one can't be placed in a country."""
    out: list[dict] = []
    for one in (location or "").split(";")[:10]:
        if one.strip():
            got = _place(one, market)
            if got and got not in out:
                out.append(got)
    return out


def applicant_countries(open_to) -> list[dict]:
    """Where people may apply from. Open to the world: Google still wants names, so the countries with their own page."""
    codes = [c for c, _ in eligibility.COUNTRIES.values()] if eligibility.WORLD in (open_to or ()) else list(open_to or ())
    names = (eligibility.country(c).removeprefix("the ") for c in codes)
    full = {"UK": "United Kingdom", "US": "United States", "UAE": "United Arab Emirates"}
    return [{"@type": "Country", "name": full.get(n, n)} for n in names if n]


def full_text(raw: str) -> str:
    """The whole description, as on the page: Google asks for all of it, not a summary."""
    lines = [x.strip() for x in (raw or "")[:7000].split("\n")]
    out: list[str] = []
    items: list[str] = []
    for x in [*lines, ""]:
        if m := re.match(r"[-*\u2022\u00b7\u25cf\u25aa]\s*(.+)", x):
            items.append(f"<li>{html.escape(m[1])}</li>")
            continue
        if items:
            out.append(f"<ul>{''.join(items)}</ul>")
            items = []
        if x:
            out.append(f"<p>{html.escape(x)}</p>")
    return "".join(out)

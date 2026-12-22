"""Company logos for the job lists.

Each company is looked up once: the logo its job feed gave us, else the icon of its own website.
The website comes from the company brief, or from a name lookup that must match exactly (name and
domain), because a wrong logo is worse than a letter. Images are kept in the database and served
from /logo/{key}, so a visitor's browser never calls anyone else.
"""

from __future__ import annotations

import logging
import re
import struct
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from sonar.models import CompanyBrief, CompanyLogo, Job

log = logging.getLogger("sonar.logos")

FEED_HOSTS = {"cdn-images.himalayas.app", "jobicy.com"}  # the only places a feed's logo is fetched from
MAX_BYTES = 200_000
MIN_PIXELS = 32
RETRY = timedelta(days=30)
_LEGAL = re.compile(r"\b(?:pvt|private|ltd|limited|inc|incorporated|llc|llp|gmbh|plc|corp|corporation|co|ag|se|bv|b\.v|sas|"
                    r"s\.a|oy|ab|kg|pte|pty)\b\.?", re.I)


def key_for(company: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", _LEGAL.sub(" ", (company or "").lower()))[:120]


def want(s, company: str, source_url: str = "") -> None:
    """Remember that this company needs a logo (the worker fetches it later)."""
    key = key_for(company)
    if len(key) < 2:
        return
    if urlsplit(source_url or "").hostname not in FEED_HOSTS:
        source_url = ""
    q = insert(CompanyLogo).values(company_key=key, company=company[:200], source_url=source_url[:1000])
    if source_url:  # a feed's own logo beats an earlier failed lookup
        q = q.on_conflict_do_update(index_elements=["company_key"], set_={"source_url": source_url[:1000], "checked_at": None},
                                    where=(CompanyLogo.image.is_(None)) & (CompanyLogo.source_url == ""))
    else:
        q = q.on_conflict_do_nothing()
    s.execute(q)


def image_type(b: bytes) -> str:
    """The image's type from its own first bytes; '' for anything else (SVG included: it can carry scripts)."""
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = struct.unpack(">II", b[16:24]) if len(b) >= 24 else (0, 0)
        return "image/png" if min(w, h) >= MIN_PIXELS else ""
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    if b[:4] == b"GIF8":
        w, h = struct.unpack("<HH", b[6:10])
        return "image/gif" if min(w, h) >= MIN_PIXELS else ""
    return ""


def _image(client: httpx.Client, url: str, **params) -> tuple[bytes, str]:
    try:
        r = client.get(url, params=params or None, follow_redirects=True)
    except httpx.HTTPError:
        return b"", ""
    if r.status_code != 200 or len(r.content) > MAX_BYTES:
        return b"", ""
    mime = image_type(r.content)
    return (r.content, mime) if mime else (b"", "")


def _host(website: str) -> str:
    h = urlsplit(website if "//" in (website or "") else f"https://{website}").hostname or ""
    return h.removeprefix("www.") if "." in h else ""


# Big recruiters whose website isn't simply their name.
_SITES = {
    "datadog": "datadoghq.com", "harvey": "harvey.ai", "theodo": "theodo.com", "grafanalabs": "grafana.com",
    "toast": "toasttab.com", "micro1": "micro1.ai", "mindrift": "mindrift.ai", "walmartinternal": "walmart.com",
    "elevenlabs": "elevenlabs.io", "palantir": "palantir.com", "handshake": "joinhandshake.com", "kong": "konghq.com",
    "alan": "alan.com", "capco": "capco.com", "generaldynamicsinformationtechnology": "gdit.com", "mercor": "mercor.com",
    "nielseniq": "nielseniq.com", "boschgroup": "bosch.com", "deliveroo": "deliveroo.co.uk", "ey": "ey.com", "ibm": "ibm.com",
    "tcs": "tcs.com", "pwcpricewaterhousecoopers": "pwc.com", "pwc": "pwc.com", "hcltech": "hcltech.com", "sap": "sap.com",
    "jpmorganchase": "jpmorganchase.com", "thermofisherscientific": "thermofisher.com"
}
_TLDS = ("com", "ai", "io", "co", "dev", "app", "in", "co.in", "org", "net", "tech", "de", "fr", "nl", "eu", "co.uk", "es", "it", "us", "so")


def find_domain(client: httpx.Client, company: str) -> str:
    """The company's website by name, only when both the name and the domain are the same word."""
    name = re.split(r"\s*[(|,]", company)[0].strip()
    if (known := _SITES.get(key_for(name)) or _SITES.get(key_for(company))) is not None:
        return known
    if re.fullmatch(r"[a-z0-9-]{2,40}\.(?:ai|io|com|co|dev|app|in)", name, re.I):  # "Mistral.ai"
        return name.lower()
    short = re.sub(r"\s+(?:group|india|technologies|global)$", "", name, flags=re.I)
    for n in dict.fromkeys((short, name)):
        key = key_for(n)
        if len(key) < 3:
            continue
        try:
            r = client.get("https://autocomplete.clearbit.com/v1/companies/suggest", params={"query": n})
            found = r.json() if r.status_code == 200 else []
        except (httpx.HTTPError, ValueError):
            continue
        fits = []
        for c in found if isinstance(found, list) else []:
            stem, _, tld = str(c.get("domain") or "").lower().partition(".")
            if stem == key and tld in _TLDS and key_for(str(c.get("name") or "")) == key:
                fits.append((_TLDS.index(tld), f"{stem}.{tld}"))
        if fits:
            return min(fits)[1]
    return ""


def fetch(limit: int = 60) -> int:
    """Look up the next companies, the ones with the most recent jobs first. Returns logos saved."""
    from sonar.db import session_scope

    now = datetime.now(timezone.utc)
    with session_scope() as s:
        recent = s.execute(select(Job.company, func.count()).where(
            Job.posted_at >= now - timedelta(days=14), Job.company != "", Job.rank > 0)
            .group_by(Job.company).order_by(func.count().desc()).limit(6000)).all()
        done = set(s.scalars(select(CompanyLogo.company_key).where(CompanyLogo.checked_at > now - RETRY)))
        have = set(s.scalars(select(CompanyLogo.company_key).where(CompanyLogo.image.is_not(None))))
        names: dict[str, str] = {}
        for company, _ in recent:
            key = key_for(company)
            if len(key) >= 2 and key not in done and key not in have:
                names.setdefault(key, company)
            if len(names) >= limit:
                break
        urls = dict(s.execute(select(CompanyLogo.company_key, CompanyLogo.source_url)
                              .where(CompanyLogo.company_key.in_(names))).all())
        sites = {key_for(c): w for c, w in s.execute(
            select(CompanyBrief.company, CompanyBrief.website).where(CompanyBrief.website != "")).all()}
    saved = 0
    with httpx.Client(timeout=8, headers={"User-Agent": "Mozilla/5.0 (compatible; HiringSonar)"}) as client:
        for key, company in names.items():
            img, mime, domain = b"", "", ""
            if urls.get(key):
                img, mime = _image(client, urls[key])
            if not img:
                domain = _host(sites.get(key, "")) or find_domain(client, company)
                if domain:
                    img, mime = _image(client, "https://www.google.com/s2/favicons", domain=domain, sz=128)
            with session_scope() as s:
                vals = {"domain": domain[:200], "image": img or None, "mime": mime, "checked_at": now}
                s.execute(insert(CompanyLogo).values(company_key=key, company=company[:200], **vals)
                          .on_conflict_do_update(index_elements=["company_key"], set_=vals))
            saved += bool(img)
    if names:
        log.info("logos: %d of %d companies", saved, len(names))
    return saved


# Which companies have a logo, kept in memory so a list of jobs costs no extra query.
_KNOWN: dict = {"at": 0.0, "keys": frozenset()}
_LOCK = threading.Lock()


def clear_cache() -> None:
    _KNOWN.update(at=0.0, keys=frozenset())


def logo_url(company: str) -> str:
    """'/logo/stripe', or '' when we have none (the page shows the first letter)."""
    if not company:
        return ""
    if (not _KNOWN["at"] or time.monotonic() - _KNOWN["at"] > 300) and _LOCK.acquire(blocking=False):
        try:
            from sonar.db import session_scope

            _KNOWN["at"] = time.monotonic()
            with session_scope() as s:
                _KNOWN["keys"] = frozenset(s.scalars(select(CompanyLogo.company_key).where(CompanyLogo.image.is_not(None))))
        except Exception:
            log.warning("could not list logos", exc_info=True)
        finally:
            _LOCK.release()
    key = key_for(company)
    return f"/logo/{key}" if key in _KNOWN["keys"] else ""

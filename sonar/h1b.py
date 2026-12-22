"""How many H-1B petitions a company got approved last fiscal year, from USCIS.

data/h1b_2026.csv is the USCIS H-1B Employer Data Hub export for fiscal year 2026 (to 30 Sep 2026),
added up by employer: https://www.uscis.gov/tools/reports-and-studies/h-1b-employer-data-hub
It holds first decisions on new, renewed, changed and transferred petitions. It shows what a company
has done, never what it will do for one job, so pages say "approved in 2026", not "sponsors".

Employers file under legal names ("STRIPE INC", "GUSTO, INC. DBA ZENPAYROLL"). A company matches only
when the names are the same once legal words are gone; the rest are in _LEGAL_NAMES by hand. A miss
shows nothing. A wrong match would mislead someone about their visa.
"""

from __future__ import annotations

import csv
import re
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, Optional

YEAR = 2026
FILE = Path(__file__).resolve().parent.parent / "data" / "h1b_2026.csv"

_LEGAL = re.compile(r"\b(?:incorporated|inc|corporation|corp|company|co|limited|ltd|llc|l l c|llp|lp|l p|pllc|pc|plc|pbc|gmbh|ag|sa|nv|bv|"
                    r"pvt|private|the)\b")
# Words a legal name adds to the name people know ("SPOTIFY USA INC", "BASETEN LABS INC"). The second set is
# common enough in unrelated names ("SIERRA TECHNOLOGIES") that the known name must be long to use it.
_PLACE = ("usa", "us", "america", "americas", "northamerica", "holdings", "ai", "io")
_KIND = ("labs", "technologies", "technology", "software", "services", "solutions", "systems", "group", "management", "financial")
_LONG = 9

# Company as shown on HiringSonar -> the legal names it files under, checked by hand.
_LEGAL_NAMES: dict[str, tuple[str, ...]] = {
    "openai": ("OPENAI OPCO LLC",), "lucid motors": ("LUCID USA INC",), "walmart": ("WAL-MART ASSOCIATES INC",),
    "amazon": ("AMAZON COM SERVICES LLC", "AMAZON WEB SERVICES INC", "AMAZON DEVELOPMENT CENTER U S INC"),
    "amazon web services": ("AMAZON WEB SERVICES INC",), "meta": ("META PLATFORMS INC",), "google": ("GOOGLE LLC",),
    "robinhood": ("ROBINHOOD MARKETS INC",), "relativity space": ("RELATIVITY ODA LLC",), "axon": ("AXON ENTERPRISE INC",),
    "centene corporation": ("CENTENE MANAGEMENT COMPANY LLC",), "centene": ("CENTENE MANAGEMENT COMPANY LLC",),
    "crusoe": ("CRUSOE ENERGY SYSTEMS LLC", "CRUSOE ENERGY SYSTEMS INC"), "ramp": ("RAMP BUSINESS CORPORATION",),
    "elastic": ("ELASTICSEARCH INC",), "ionq": ("IONQ QUANTUM, INC.", "IONQ QUANTUM INC"), "headway.co": ("THERAPYMATCH INC DBA HEADWAY",),
    "sofi": ("SOCIAL FINANCE LLC",), "ge healthcare": ("GE PRECISION HEALTHCARE LLC", "GE HEALTHCARE IITS USA CORPORATION"),
    "ge vernova": ("GE VERNOVA INTERNATIONAL LLC",), "beigene": ("BEONE MEDICINES USA INC",), "hims & hers": ("HIMS INC",),
    "via": ("VIA TRANSPORTATION INC",), "faire": ("FAIRE WHOLESALE INC",), "imc": ("IMC AMERICAS INC",),
    "labcorp": ("LABORATORY CORPORATION OF AMERICA HOLDINGS", "LABORATORY CORPORATION OF AMERICA"), "veeva": ("VEEVA SYSTEMS INC",),
    "pearson": ("PEARSON EDUCATION INC", "NCS PEARSON INC"), "upstart": ("UPSTART NETWORK INC",), "cisco": ("CISCO SYSTEMS INC",),
    "cresta": ("CRESTA INTELLIGENCE INC",), "together ai": ("TOGETHER COMPUTER INC",), "r1 rcm": ("R1 RCM HOLDCO INC.", "R1 RCM HOLDCO INC"),
    "baker tilly": ("BAKER TILLY ADVISORY GROUP LP",), "6sense": ("6SENSE INSIGHTS INC",), "the cigna group": ("CIGNA-EVERNORTH SERVICES INC",),
    "cigna": ("CIGNA-EVERNORTH SERVICES INC",), "exl": ("EXLSERVICE COM LLC",), "fin": ("INTERCOM INC",), "turing": ("TURING ENTERPRISES INC.",),
    "gxo logistics": ("GXO LOGISTICS SUPPLY CHAIN INC", "GXO LOGISTICS CORPORATE SERVICES INC"), "nbcuniversal": ("NBCUNIVERSAL MEDIA LLC",),
    "intuitive": ("INTUITIVE SURGICAL OPERATIONS INC", "INTUITIVE SURGICAL INC"), "modal": ("MODAL LABS INC",), "fis": ("FIS MANAGEMENT SERVICES LLC",),
    "first citizens": ("FIRST CITIZENS BANK AND TRUST CO",), "instacart": ("MAPLEBEAR INC D B A INSTACART",), "spacex": ("SPACE EXPLORATION TECHNOLOGIES CORP",),
    "tiktok": ("TIKTOK INC", "TIKTOK USDS JOINT VENTURE LLC"), "uber": ("UBER TECHNOLOGIES INC",), "oracle": ("ORACLE AMERICA INC",),
    "ibm": ("IBM CORPORATION",), "deloitte": ("DELOITTE CONSULTING LLP", "DELOITTE AND TOUCHE LLP", "DELOITTE TAX LLP"),
    "ey": ("ERNST AND YOUNG U S LLP",), "ernst & young": ("ERNST AND YOUNG U S LLP",), "visa": ("VISA TECHNOLOGY AND OPERATIONS LLC", "VISA U S A INC"),
    "mastercard": ("MASTERCARD TECHNOLOGIES LLC", "MASTERCARD INTERNATIONAL INCORPORATED"),
    "capital one": ("CAPITAL ONE SERVICES LLC", "CAPITAL ONE NATIONAL ASSOCIATION"), "goldman sachs": ("GOLDMAN SACHS AND CO LLC", "GOLDMAN SACHS SERVICES LLC"),
    "citadel": ("CITADEL AMERICAS SERVICES LLC",), "citadel securities": ("CITADEL SECURITIES AMERICAS SERVICES LLC",), "jane street": ("JANE STREET GROUP, LLC", "JANE STREET GROUP LLC"),
    "two sigma": ("TWO SIGMA INVESTMENTS LP",), "cursor": ("ANYSPHERE, INC.",), "chime": ("CHIME FINANCIAL INC",), "mercury": ("MERCURY TECHNOLOGIES INC",),
    "rippling": ("PEOPLE CENTER INC D B A RIPPLING",), "hex": ("HEX TECHNOLOGIES INC",), "sigma": ("SIGMA COMPUTING INC",), "sigma computing": ("SIGMA COMPUTING INC",),
    "elevenlabs": ("ELEVEN LABS INC",), "oscar health": ("OSCAR MANAGEMENT CORPORATION DBA OSCAR HEALTH",), "t-mobile": ("T-MOBILE USA INC",),
    "ntt data": ("NTT DATA AMERICAS INC", "NTT DATA SERVICES LLC"), "liberty mutual": ("LIBERTY MUTUAL GROUP INC", "LIBERTY MUTUAL TECHNOLOGY GROUP INC"),
    "temporal": ("TEMPORAL TECHNOLOGIES INC",), "planet": ("PLANET LABS PBC",), "notion": ("NOTION LABS INC",),
    "jpmorgan chase & co.": ("JPMORGAN CHASE AND CO",), "jpmorgan chase": ("JPMORGAN CHASE AND CO",), "scale ai": ("SCALE AI INC",),
    "thermo fisher scientific": ("THERMO FISHER SCIENTIFIC INC",), "1x": ("1X TECHNOLOGIES INC",), "match group": ("MATCH GROUP AMERICAS LLC",),
}
# Same letters, different company.
_NOT = {"rho", "clera", "halter", "lemonade", "nationwide", "headway", "axon networks", "fuse", "pointone", "prolific", "columbus", "sierra", "seismic"}


def _words(name: str) -> str:
    n = (name or "").lower().replace("&", " and ")
    n = re.sub(r"[.']", "", n)
    n = re.sub(r"\bu s( a)?\b", lambda m: "usa" if m[1] else "us", re.sub(r"[^a-z0-9]+", " ", n))
    return re.sub(r"\s+", " ", n).strip()


def key(name: str) -> str:
    return re.sub(r"\s+", "", _LEGAL.sub(" ", _words(name)))


class Record(NamedTuple):
    """One employer's petitions last year. `approved` is every kind; the next three are parts of it."""

    approved: int = 0
    new: int = 0       # "New employment": someone starting on an H-1B at this employer
    transfer: int = 0  # "Change of employer": someone who moved here from another H-1B employer
    renewal: int = 0   # "Continuation": the same person at the same employer
    denied: int = 0

    @property
    def hired(self) -> int:
        """People who joined on an H-1B, rather than staff whose paperwork was renewed or changed."""
        return self.new + self.transfer

    def plus(self, other: "Record") -> "Record":
        return Record(*(a + b for a, b in zip(self, other)))


@lru_cache(maxsize=1)
def _records() -> tuple[dict[str, Record], dict[str, Record]]:
    """(record by employer key, record by exact legal name). A "doing business as" name counts too,
    unless it is short: "HEX INC DBA HEXTRONICS" is not Hex."""
    by_key: dict[str, Record] = {}
    by_name: dict[str, Record] = {}
    if not FILE.exists():
        return by_key, by_name
    with FILE.open(newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            n = r["employer"]
            rec = Record(*(int(r[k]) for k in Record._fields))
            by_name[n] = rec
            parts = re.split(r"\b(?:d ?b ?a|dba|doing business as)\b", n, flags=re.I)
            keys = {key(n)} | {k for k in map(key, parts) if len(k) >= 5}
            for k in keys - {""}:
                by_key[k] = by_key.get(k, Record()).plus(rec)
    return by_key, by_name


@lru_cache(maxsize=20000)
def record(company: str) -> Optional[Record]:
    """This company's petitions in the last fiscal year; None when we aren't sure it's the same one."""
    name = (company or "").strip().rstrip(",").lower()
    if not name or name in _NOT:
        return None
    by_key, by_name = _records()
    if name in _LEGAL_NAMES:
        total = Record()
        for n in _LEGAL_NAMES[name]:
            total = total.plus(by_name.get(n, Record()))
        return total if total.approved else None
    k = key(company)
    if len(k) < 3:
        return None
    if k in by_key:
        # One or two petitions under a short, common word ("MOTIVE INC") may well be someone else.
        return by_key[k] if by_key[k].approved >= 3 or len(k) > 8 else None
    if len(k) >= 6:
        for w in _PLACE + (_KIND if len(k) >= _LONG else ()):
            if k + w in by_key:
                return by_key[k + w]
    return None


def approved(company: str) -> int:
    """H-1B petitions approved for this company in the last fiscal year; 0 when we aren't sure."""
    rec = record(company)
    return rec.approved if rec else 0

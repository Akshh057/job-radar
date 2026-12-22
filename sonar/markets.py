"""Markets and cities: India, United States, UK & Europe, and Global Remote.

Single source of truth shared by scrapers, ingestion, matching, onboarding, and public filters.
"""

from __future__ import annotations

import re
from typing import Iterable

MARKETS = ("india", "us", "europe", "global")

MARKET_LABELS = {
    "india": "India",
    "us": "United States",
    "europe": "UK & Europe",
    "global": "Global Remote",
}

CITIES_BY_MARKET: dict[str, list[str]] = {
    "india": [
        "Ahmedabad", "Bengaluru", "Chandigarh", "Chennai", "Coimbatore", "Delhi",
        "Gurugram", "Hyderabad", "Indore", "Jaipur", "Kochi", "Kolkata",
        "Mumbai", "Noida", "Pune",
    ],
    "us": [
        "Atlanta", "Austin", "Boston", "Chicago", "Denver", "Los Angeles",
        "Miami", "New York", "San Francisco", "Seattle",
    ],
    "europe": [
        "Amsterdam", "Barcelona", "Berlin", "Dublin", "London", "Munich",
        "Paris", "Stockholm", "Warsaw", "Zurich",
    ],
}

INDIAN_CITIES: set[str] = set(CITIES_BY_MARKET["india"])
US_CITIES: set[str] = set(CITIES_BY_MARKET["us"])
EUROPE_CITIES: set[str] = set(CITIES_BY_MARKET["europe"])
ALL_CITIES: set[str] = INDIAN_CITIES | US_CITIES | EUROPE_CITIES

CITY_TO_MARKET: dict[str, str] = {
    city: market
    for market, cities in CITIES_BY_MARKET.items()
    for city in cities
}

CITY_ALIASES: dict[str, str] = {
    # India
    "bangalore": "Bengaluru", "bengaluru": "Bengaluru",
    "gurgaon": "Gurugram", "gurugram": "Gurugram",
    "bombay": "Mumbai", "mumbai": "Mumbai", "navi mumbai": "Mumbai",
    "delhi": "Delhi", "new delhi": "Delhi", "delhi ncr": "Delhi", "ncr": "Delhi",
    "noida": "Noida", "greater noida": "Noida",
    "hyderabad": "Hyderabad", "pune": "Pune", "chennai": "Chennai", "kolkata": "Kolkata",
    "ahmedabad": "Ahmedabad", "jaipur": "Jaipur", "kochi": "Kochi", "cochin": "Kochi",
    "chandigarh": "Chandigarh", "indore": "Indore", "coimbatore": "Coimbatore",
    # United States
    "san francisco": "San Francisco", "sf": "San Francisco", "bay area": "San Francisco",
    "san francisco bay area": "San Francisco", "silicon valley": "San Francisco",
    "palo alto": "San Francisco", "mountain view": "San Francisco", "menlo park": "San Francisco",
    "san jose": "San Francisco", "oakland": "San Francisco",
    "new york": "New York", "new york city": "New York", "nyc": "New York",
    "manhattan": "New York", "brooklyn": "New York",
    "seattle": "Seattle", "bellevue": "Seattle",
    "austin": "Austin", "boston": "Boston", "cambridge": "Boston",
    "los angeles": "Los Angeles", "la": "Los Angeles", "santa monica": "Los Angeles",
    "chicago": "Chicago", "denver": "Denver", "boulder": "Denver",
    "miami": "Miami", "atlanta": "Atlanta",
    # UK & Europe
    "london": "London", "greater london": "London",
    "berlin": "Berlin", "amsterdam": "Amsterdam", "dublin": "Dublin",
    "paris": "Paris", "munich": "Munich", "münchen": "Munich",
    "zurich": "Zurich", "zürich": "Zurich", "stockholm": "Stockholm",
    "barcelona": "Barcelona", "warsaw": "Warsaw", "warszawa": "Warsaw",
}

INDIA_RE = re.compile(
    r"\b(india|bengaluru|bangalore|mumbai|delhi|new delhi|gurugram|gurgaon|noida|hyderabad|pune|chennai|"
    r"kolkata|ahmedabad|jaipur|chandigarh|kochi|indore|coimbatore)\b", re.I,
)
US_RE = re.compile(
    r"\b(united states|u\.s\.a?\.?|usa|us only|us remote|remote\s*[-–/]\s*us\b|"
    r"san francisco|bay area|silicon valley|new york|nyc|seattle|"
    r"austin|boston|los angeles|chicago|denver|miami|atlanta|california|texas|washington|massachusetts|"
    r"colorado|illinois|florida|georgia)\b"
    r"|,\s*(?:CA|NY|TX|WA|MA|IL|CO|FL|GA|VA|NC|NJ|PA|OR|AZ|UT|DC|US)\b", re.I,
)
EUROPE_RE = re.compile(
    r"\b(united kingdom|\buk\b|england|scotland|ireland|germany|netherlands|france|spain|switzerland|"
    r"sweden|poland|europe|emea|london|berlin|amsterdam|dublin|paris|munich|münchen|zurich|zürich|"
    r"stockholm|barcelona|warsaw|madrid|lisbon|prague|vienna|copenhagen|oslo|helsinki|milan)\b", re.I,
)
REMOTE_RE = re.compile(r"\b(remote|work from home|wfh|anywhere|worldwide|distributed)\b", re.I)
WORLDWIDE_RE = re.compile(r"\b(worldwide|anywhere|global(?:ly)?|work from anywhere|international)\b", re.I)
# Countries/regions outside our 3 supported local markets (India, US, UK/Europe).
# A post saying "Costa Rica (Remote)" or "Canada (Remote)" is restricted to that country,
# NOT open worldwide.
FOREIGN_COUNTRY_RE = re.compile(
    r"\b(canada|ontario|quebec|british columbia|alberta|toronto|vancouver|montreal|nunavut|"
    r"costa rica|brazil|brasil|sao paulo|mexico|argentina|colombia|chile|peru|uruguay|latam|"
    r"latin america|south america|australia|sydney|melbourne|new zealand|anz|apac|"
    r"singapore|japan|tokyo|south korea|seoul|china|hong kong|taiwan|philippines|vietnam|"
    r"indonesia|malaysia|thailand|pakistan|bangladesh|sri lanka|nigeria|kenya|south africa|"
    r"egypt|morocco|ghana|uae|dubai|abu dhabi|saudi arabia|qatar|israel|tel aviv|turkey|russia|ukraine|"
    r"serbia|bosnia|croatia|montenegro|romania|bulgaria|hungary|greece|slovakia|slovenia|belarus|georgia|armenia)\b",
    re.I,
)


def canonical_city(c: str) -> str:
    cleaned = (c or "").strip()
    return CITY_ALIASES.get(cleaned.lower(), cleaned.title())


def extract_cities(location: str, limit: int = 6) -> list[str]:
    """Recognised cities from a location string (India, US, UK & Europe), deduped in order."""
    out: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,/;|()\-–—]|\bor\b", location or "", flags=re.I):
        cand = canonical_city(part)
        if cand in ALL_CITIES and cand not in seen:
            seen.add(cand)
            out.append(cand)
            if len(out) >= limit:
                break
    return out


def is_supported_location(location: str) -> bool:
    """True for roles in India, United States, UK/Europe, or explicitly Remote."""
    loc = location or ""
    return bool(INDIA_RE.search(loc) or US_RE.search(loc) or EUROPE_RE.search(loc) or REMOTE_RE.search(loc))


_ASIA_RE = re.compile(r"\b(?:asia|apac|asia[- ]pacific)\b", re.I)


def is_foreign_regional_remote(location: str, wanted_markets: set[str] | Iterable[str] = ()) -> bool:
    """True when a location restricts remote work to a country outside India/US/Europe
    (e.g. 'Costa Rica (Remote)', 'Canada (Remote)', 'Brazil (Remote)'), unless it also
    explicitly mentions worldwide/anywhere or one of the user's supported markets."""
    loc = (location or "").strip()
    if wanted_markets and "india" not in set(wanted_markets) and _ASIA_RE.search(loc) and not WORLDWIDE_RE.search(loc) \
            and not (US_RE.search(loc) or EUROPE_RE.search(loc)):
        return True
    if not loc or not FOREIGN_COUNTRY_RE.search(loc):
        return False
    if WORLDWIDE_RE.search(loc):
        return False
    wanted = set(wanted_markets)
    if ("india" in wanted or not wanted) and INDIA_RE.search(loc):
        return False
    if ("us" in wanted or not wanted) and US_RE.search(loc):
        return False
    if ("europe" in wanted or not wanted) and EUROPE_RE.search(loc):
        return False
    return True


def detect_market(location: str = "", cities: Iterable[str] = (), remote: bool = False) -> str:
    """Classify a job into india | us | europe | global | other."""
    city_markets = {CITY_TO_MARKET[c] for c in cities if c in CITY_TO_MARKET}
    loc = location or ""
    if "india" in city_markets or INDIA_RE.search(loc):
        return "india"
    if "us" in city_markets or US_RE.search(loc):
        return "us"
    if "europe" in city_markets or EUROPE_RE.search(loc):
        return "europe"
    if is_foreign_regional_remote(loc):
        return "other"
    if remote or REMOTE_RE.search(loc):
        return "global"
    return "global"


def effective_markets(profile) -> list[str]:
    """Which markets a job seeker wants.

    Uses explicit `profile.markets` when set; otherwise infers from chosen cities, or
    defaults to ['india'] so existing profiles keep their exact behaviour.
    """
    explicit = [m for m in (getattr(profile, "markets", None) or []) if m in MARKETS]
    if explicit:
        return explicit
    from_cities = sorted({CITY_TO_MARKET[c] for c in (getattr(profile, "cities", None) or []) if c in CITY_TO_MARKET})
    return from_cities or ["india"]

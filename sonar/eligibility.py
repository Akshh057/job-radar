"""Where someone has to live to apply for a remote job.

`open_to(...)` gives a list of country codes ("ph", "br"), or ["*"] when the job is open worldwide,
or [] when nothing says who can apply. "Remote" alone proves nothing: We Work Remotely files many
US-only jobs (Affirm, Reddit, Instacart) under "anywhere in the world", so a bare "Remote" only
counts from feeds that state the countries a job is limited to, and never when the post itself
says otherwise. A wrong "yes" wastes an applicant's evening; a missed job doesn't, so doubt means [].

Stored in jobs.open_to by sonar.quality (bump its VERSION after changing a rule here).
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Iterable

WORLD = "*"

# code -> names as job feeds write them (lower case)
_NAMES: dict[str, tuple[str, ...]] = {
    "af": ("afghanistan",), "al": ("albania",), "dz": ("algeria",), "ad": ("andorra",), "ao": ("angola",),
    "ar": ("argentina",), "am": ("armenia",), "au": ("australia",), "at": ("austria",), "az": ("azerbaijan",),
    "bh": ("bahrain",), "bd": ("bangladesh",), "by": ("belarus",), "be": ("belgium",), "bz": ("belize",),
    "bj": ("benin",), "bo": ("bolivia",), "ba": ("bosnia and herzegovina", "bosnia"), "bw": ("botswana",),
    "br": ("brazil", "brasil"), "bg": ("bulgaria",), "bf": ("burkina faso",), "kh": ("cambodia",),
    "cm": ("cameroon",), "ca": ("canada",), "cl": ("chile",), "cn": ("china",), "co": ("colombia",),
    "cr": ("costa rica",), "hr": ("croatia",), "cy": ("cyprus",), "cz": ("czechia", "czech republic"),
    "dk": ("denmark",), "do": ("dominican republic",), "ec": ("ecuador",), "eg": ("egypt",),
    "sv": ("el salvador",), "ee": ("estonia",), "et": ("ethiopia",), "fi": ("finland",), "fr": ("france",),
    "ge": ("georgia",), "de": ("germany",), "gh": ("ghana",), "gr": ("greece",), "gt": ("guatemala",),
    "hn": ("honduras",), "hk": ("hong kong",), "hu": ("hungary",), "is": ("iceland",), "in": ("india",),
    "id": ("indonesia",), "iq": ("iraq",), "ie": ("ireland",), "il": ("israel",), "it": ("italy",),
    "ci": ("ivory coast", "côte d'ivoire", "cote d'ivoire"), "jm": ("jamaica",), "jp": ("japan",), "jo": ("jordan",),
    "kz": ("kazakhstan",), "ke": ("kenya",), "kw": ("kuwait",), "lv": ("latvia",), "lb": ("lebanon",),
    "lt": ("lithuania",), "lu": ("luxembourg",), "my": ("malaysia",), "mt": ("malta",), "mu": ("mauritius",),
    "mx": ("mexico", "méxico"), "md": ("moldova",), "me": ("montenegro",), "ma": ("morocco",), "np": ("nepal",),
    "nl": ("netherlands", "the netherlands"), "nz": ("new zealand",), "ni": ("nicaragua",), "ng": ("nigeria",),
    "mk": ("north macedonia",), "no": ("norway",), "om": ("oman",), "pk": ("pakistan",), "pa": ("panama",),
    "py": ("paraguay",), "pe": ("peru",), "ph": ("philippines",), "pl": ("poland",), "pt": ("portugal",),
    "pr": ("puerto rico",), "qa": ("qatar",), "ro": ("romania",), "rw": ("rwanda",), "sa": ("saudi arabia",),
    "sn": ("senegal",), "rs": ("serbia",), "sg": ("singapore",), "sk": ("slovakia",), "si": ("slovenia",),
    "za": ("south africa",), "kr": ("south korea",), "es": ("spain",), "lk": ("sri lanka",), "se": ("sweden",),
    "ch": ("switzerland",), "tw": ("taiwan",), "tz": ("tanzania",), "th": ("thailand",),
    "tn": ("tunisia",), "tr": ("turkey", "türkiye", "turkiye"), "ug": ("uganda",), "ua": ("ukraine",),
    "ae": ("united arab emirates", "uae", "dubai"), "gb": ("united kingdom", "uk", "england", "scotland", "london"),
    "us": ("united states", "united states of america", "usa", "us", "u.s.", "u.s.a."),
    "uy": ("uruguay",), "uz": ("uzbekistan",), "ve": ("venezuela",), "vn": ("vietnam",), "zm": ("zambia",),
    "zw": ("zimbabwe",),
}
_CODE = {n: c for c, names in _NAMES.items() for n in names}

EUROPE = ("al", "ad", "at", "ba", "be", "bg", "ch", "cy", "cz", "de", "dk", "ee", "es", "fi", "fr", "gb", "gr", "hr",
          "hu", "ie", "is", "it", "lt", "lu", "lv", "md", "me", "mk", "mt", "nl", "no", "pl", "pt", "ro", "rs", "se",
          "si", "sk", "ua")
AFRICA = ("ao", "bf", "bj", "bw", "ci", "cm", "dz", "eg", "et", "gh", "ke", "ma", "mu", "ng", "rw", "sn", "tn", "tz",
          "ug", "za", "zm", "zw")
MIDDLE_EAST = ("ae", "bh", "eg", "il", "iq", "jo", "kw", "lb", "om", "qa", "sa", "tr")
LATAM = ("ar", "bo", "br", "bz", "cl", "co", "cr", "do", "ec", "gt", "hn", "mx", "ni", "pa", "pe", "pr", "py", "sv",
         "uy", "ve")
ASIA = ("bd", "cn", "hk", "id", "in", "jp", "kh", "kr", "lk", "my", "np", "ph", "pk", "sg", "th", "tw", "vn")
_REGIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (r"emea", EUROPE + MIDDLE_EAST + AFRICA),
    (r"europe(?:an union)?|eu", EUROPE),
    (r"americas|amer", LATAM + ("us", "ca")),
    (r"latam|latin america|south america", LATAM),
    (r"apac|asia[- ]pacific", ASIA + ("au", "nz")),
    # A part of a continent is not the whole of it: "Southeast Asia" isn't open to people in Pakistan.
    (r"south[- ]?east(?:ern)? asia", ("id", "kh", "my", "ph", "sg", "th", "vn")),
    (r"south(?:ern)? asia", ("bd", "in", "lk", "np", "pk")),
    (r"east(?:ern)? asia", ("cn", "hk", "jp", "kr", "tw")),
    (r"asia", ASIA),
    (r"middle east|mena", MIDDLE_EAST),
    (r"west(?:ern)? africa", ("bf", "bj", "ci", "gh", "ng", "sn")),
    (r"east(?:ern)? africa", ("et", "ke", "rw", "tz", "ug")),
    (r"north(?:ern)? africa", ("dz", "eg", "ma", "tn")),
    (r"southern africa", ("ao", "bw", "mu", "za", "zm", "zw")),
    (r"africa", AFRICA),
    (r"north america", ("us", "ca")),
)
# Longest names first, so "south africa" isn't read as "africa" and "north macedonia" stays whole.
_NAME_RE = re.compile(r"(?<![\w.])(" + "|".join(sorted(map(re.escape, _CODE), key=len, reverse=True)) + r")(?![\w])", re.I)
_REGION_RES = [(re.compile(rf"\b(?:{p})\b", re.I), codes) for p, codes in _REGIONS]
_WORLD_RE = re.compile(r"\b(?:worldwide|anywhere|global(?:ly)?)\b", re.I)
# "US" in a sentence is often the word "us"; only capitals count there.
_US_WORD = re.compile(r"(?<![\w.])us(?![\w])")

# Feeds that list the countries a job is limited to, so no list means there is no limit.
_LISTS_LIMITS = ("himalayas", "jobicy", "remotive")

# A post that says outright it's open to the world. "Customers worldwide" must not match.
_SAYS_WORLD = re.compile(
    r"\bremote\W{0,4}(?:worldwide|anywhere in the world|global(?:ly)?\b(?!\s+\w+\s+(?:team|company|leader)))"
    r"|\b(?:work|working|hire|hiring|apply|live|based|located)\s+(?:remotely\s+)?(?:from\s+)?anywhere in the world"
    r"|\bopen (?:to (?:candidates|applicants|people)\s+)?(?:worldwide|globally|anywhere)"
    r"|\blocation\s*:?\s*(?:remote\W{0,4})?(?:\(?work from anywhere|worldwide|anywhere in the world)",
    re.I)

# Words that limit where someone can apply from, whatever the feed's label says.
_LIMITS = re.compile(
    r"\b(?:candidates?|applicants?|position|role|job|roles|positions|you(?:['’]re| are)?|must be|must|need to be|open to|"
    r"required to be|individuals|professionals|team members?|employees?)\b[^.\n]{0,60}"
    r"\b(?:based|located|residing|resident|reside|resides|living|live|domiciled)\s+(?:and\s+\w+\s+)?(?:in|within)\b"
    r"|^\W*(?:based|located)\s+(?:in|or near|near)\b"
    r"|\b(?:authori[sz]ed|authori[sz]ation|eligible|eligibility|right|permitted|permission|permit) to work\b"
    r"|\bwork (?:authori[sz]ation|permit|visa)\b|\bemployment eligibility\b|\be-?verify\b"
    r"|\b(?:visa|immigration|employment) sponsorship\b|\bwithout sponsorship\b"
    r"|\b(?:u\.?s\.?a?|uk|eu|canada|canadian|european|american|indian|filipino)[- ]*(?:only|based|residents?|citizens?|citizenship)\b"
    r"|\blicen[sc]ed? (?:in|to practice)\b|\b(?:state|active) licen[sc]e|\bresidents? of\b|\bcitizenship\b|\bsecurity clearance\b|\bhybrid\b|\bon-?site\b"
    r"|\b401\s*\(?k\)?|\bW-?2\b|\bat-will\b|\bequal opportunity employer[^.\n]{0,80}\bfederal\b"
    r"|\bpay (?:range|transparency)[^.\n]{0,60}\b(?:colorado|california|new york|washington)\b"
    r"|\b(?:from|within|in) an? (?:european|us|u\.s\.|american|north american|asian) time ?zone",
    re.I | re.M)
# Words that look like a limit and aren't: where the clients are, the kind of cloud, the equal-opportunity list.
_WHO_ELSE = (r"business(?:es)?|customers?|clients?|patients?|tenants?|compan(?:y|ies)|contractors?|firms?|vendors?|startups?|brands?|leads?|"
             r"prospects?|properties|partners?|suppliers?|agenc(?:y|ies)|practices?|homeowners?|sellers?")
_EQUAL = r"religion|orientation|ethnicity|ancestry|national origin|marital status|disability|veteran"
_NO_LIMIT = re.compile(
    rf"\b(?:u\.?s\.?a?|uk|eu|canad(?:a|ian)|european|american)[- ]*based\s+(?:[\w&/-]+\s+){{0,3}}(?:{_WHO_ELSE})\b"
    r"|\bhybrid\s+(?:cloud|environments?|infrastructure|product|mobile|apps?|search|architecture|devops)\b"
    rf"|\b(?:{_EQUAL})\b[^.\n]{{0,120}}\bcitizenship\b|\bcitizenship\b[^.\n]{{0,120}}\b(?:{_EQUAL})\b", re.I)


def _limited(body: str) -> bool:
    return bool(_LIMITS.search(_NO_LIMIT.sub(" ", body)))


# Said of the applicants themselves, so it counts even when the listing's place is one country: "we welcome applicants
# from anywhere in the world, please disregard the listed countries". Not "work from anywhere" among the perks.
_TAKES_ALL = re.compile(
    r"\b(?:candidates?|applicants?|applications?)\s+(?:(?:who|may|can|are)\s+){0,2}(?:(?:reside|live|living|based|located|be based|be located)\s+)?"
    r"(?:in|from)\s+(?:anywhere in the world|any country)\b(?!\s+(?:where|in which|with))"
    r"|\byou can (?:live|reside|be based|be located)\s+(?:and work\s+)?(?:in any country|anywhere in the world)\b"
    r"|\bopen to (?:candidates|applicants|people) (?:worldwide|globally|anywhere in the world)\b"
    r"|\bwe (?:\w+ ){0,5}hire (?:people )?(?:worldwide|anywhere in the world)\b", re.I)
# On a company's own career page the place is often the office, and the post says who else may apply.
_CAREER_PAGES = ("greenhouse", "ashby", "lever", "workable", "recruitee", "breezy", "smartrecruiters", "oracle")
_ALSO_RE = re.compile(
    r"\b(?:candidates?|applicants?|you)?\s*must be (?:based|located|residing)\s+(?:anywhere\s+)?(?:in|within)\s+"
    r"|\bopen to (?:\w+ ){0,3}(?:candidates|applicants)\s+(?:based |located )?(?:in|across|from)\s+"
    r"|\bremote anywhere (?:in|across)\s+"
    r"|\blocations?\s*:\s*(?:fully |100% )?remote\s*\(\s*", re.I)
_US_PLACES = re.compile(
    r"\b(?:NYC|New York|Bay Area|San Francisco|Los Angeles|Chicago|Boston|Texas|Dallas|Austin|Houston|Atlanta|Denver|Seattle|"
    r"California|Florida|Colorado|Virginia|Pennsylvania|New Jersey|Ohio|Michigan|Illinois|Arizona|Washington|Midwest|Northeast|Southeast|Southwest|Pacific Northwest|FedRAMP|Federal|"
    r"US|USA|U\.S\.)(?![\w])")


# Places employers write without their country. Only names that can't be mistaken for somewhere else.
_CITIES = {
    "us": "alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|hawaii|idaho|illinois|indiana|iowa|"
          "kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|"
          "new hampshire|new jersey|new mexico|new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|"
          "south carolina|south dakota|tennessee|texas|utah|vermont|virginia|west virginia|wisconsin|wyoming|washington|"
          "san francisco|los angeles|chicago|boston|seattle|austin|denver|atlanta|miami|dallas|houston|san diego|nyc|bay area",
    "ca": "ontario|quebec|british columbia|alberta|toronto|vancouver|montreal|montréal|calgary|edmonton|ottawa|mississauga",
    "gb": "manchester|edinburgh|bristol|leeds|belfast|glasgow", "fr": "paris|lyon|bordeaux|toulouse|nantes",
    "de": "berlin|munich|münchen|hamburg|cologne|köln|frankfurt|stuttgart|düsseldorf", "es": "madrid|barcelona|valencia|malaga|málaga",
    "it": "milan|milano|rome|roma|turin", "pt": "lisbon|lisboa|porto", "nl": "amsterdam|rotterdam|utrecht", "ie": "dublin",
    "pl": "warsaw|warszawa|krakow|kraków|wroclaw|wrocław|gdansk", "se": "stockholm|gothenburg", "fi": "helsinki|espoo",
    "dk": "copenhagen", "no": "oslo", "at": "vienna", "ch": "zurich|zürich|geneva", "be": "brussels", "cz": "prague|brno",
    "hu": "budapest", "ro": "bucharest|cluj", "bg": "sofia", "gr": "athens", "rs": "belgrade", "hr": "zagreb", "ua": "kyiv|kiev|lviv",
    "tr": "istanbul|ankara", "il": "tel aviv", "ae": "abu dhabi", "sa": "riyadh|jeddah", "eg": "cairo", "ng": "lagos|abuja",
    "ke": "nairobi", "gh": "accra", "za": "cape town|johannesburg", "ma": "casablanca",
    "in": "bengaluru|bangalore|mumbai|delhi|hyderabad|pune|chennai|kolkata|gurugram|gurgaon|noida|ahmedabad",
    "pk": "karachi|lahore|islamabad", "bd": "dhaka", "lk": "colombo", "ph": "manila|cebu|makati", "id": "jakarta",
    "my": "kuala lumpur", "th": "bangkok", "vn": "hanoi|ho chi minh city", "jp": "tokyo", "au": "sydney|melbourne|brisbane|perth",
    "nz": "auckland|wellington", "br": "são paulo|sao paulo|rio de janeiro|curitiba", "mx": "mexico city|guadalajara|monterrey",
    "co": "bogota|bogotá|medellin|medellín", "ar": "buenos aires", "pe": "lima", "cl": "santiago",
}
_CITY_RES = [(re.compile(rf"\b(?:{names})\b", re.I), code) for code, names in _CITIES.items()]


def codes_in(text: str, *, sentence: bool = False) -> list[str]:
    """Country codes named in a location ("Brazil (Remote)", "EMEA"). sentence: running text, where 'us' is a word."""
    if sentence:
        text = _US_WORD.sub(" ", text or "")
    out: list[str] = []
    rest = _NAME_RE.sub(lambda m: out.append(_CODE[m.group(1).lower()]) or " ", text or "")
    for rx, codes in _REGION_RES:
        if rx.search(rest):
            out += codes
            rest = rx.sub(" ", rest)
    return list(dict.fromkeys(out))


def from_names(names: Iterable[str]) -> list[str]:
    """A feed's own list of countries, whole (the location text shows only the first few)."""
    return sorted(codes_in(" ; ".join(str(n) for n in names)))


# Where a post says its applicants must be, in its own words: "open to candidates in Nigeria", "Remote - Pakistan only",
# "must be based in the Philippines", "Location: Lahore, Pakistan". Not where its customers, offices or team are.
_WHO_RE = re.compile(
    r"\b(?:open to|hiring|accepting|considering|prefer(?:ring)?|only|all|for)?\s*(?:candidates?|applicants?)\s+"
    r"(?:(?:who (?:are|live|reside)\s+)?(?:currently\s+)?(?:based|located|residing|living)?\s*)(?:in|from|across|within)\s+"
    r"|\bapplications from\s+"
    r"|\bopen to (?:\w+\s+){0,4}(?:in|from|across|within)\s+"
    r"|\b(?:must|should|need to|have to|required to)\s+(?:be\s+)?(?:currently\s+)?(?:based|located|resid(?:e|ing)|live|living)\s+(?:in|within)\s+"
    r"|\bremote(?:ly)?\s*(?:[-\u2013\u2014,:(|]+\s*)?(?:(?:from|in|within|across)\s+)?(?=[A-Z])"
    r"|\b(?:job |work )?(?:location|locations|hiring regions?|hiring locations?|eligible countries)\s*:\s*", re.I)
_POSTS = ("linkedin", "x", "bluesky", "hn")
_SAYS_REMOTE = re.compile(r"\bremote(?:ly)?\b|\bwork(?:ing)? from home\b|\bwfh\b", re.I)
_LEAD_IN = re.compile(r"(?:anywhere (?:in|within|across)|across|within|the|all of|any of|following countries:?|remote|[-,(/&|:]|and|or|\s)+", re.I)
# "You don't have to be based in Pakistan"; "Headquarters: Remote, Ireland" is the company's address.
_NOT = re.compile(r"(?:\b(?:not?|cannot|unable|except|excluding|outside|headquarters)\b|n['\u2019]t\b)[^.\n]{0,40}$", re.I)


# "Applicants in the EU: read our privacy notice", "Candidates in Colorado: the pay range is ...": the law's words, not the job's.
_LEGAL = re.compile(r"privacy|gdpr|data protection|personal (?:data|information)|pay range|salary range|compensation|accommodation|ordinance|act\b", re.I)


def said_in(text: str, words: re.Pattern = _WHO_RE) -> list[str]:
    """Countries a post names as where its applicants must be; [] when it doesn't say."""
    text = (text or "")[:8000]
    out: list[str] = []
    for m in words.finditer(text):
        if _NOT.search(text[max(0, m.start() - 45):m.start()]):
            continue
        if _LEGAL.search(text[max(0, m.start() - 80):m.end() + 120]):
            continue
        at, line = m.end(), m[0].rstrip().endswith(":")
        end = min(len(text), at + 140)
        if line:  # "Location: Lahore, Pakistan": the country may follow a city, all on that line
            out += codes_in(re.split(r"[.\n;]", text[at:end])[0][:70], sentence=True)
            continue
        while at < end:  # a run of places: "Mexico, Colombia, Egypt & Pakistan"
            if lead := _LEAD_IN.match(text, at):
                at = lead.end()
            hit = _NAME_RE.match(text, at) or next((x for rx, _ in _REGION_RES if (x := rx.match(text, at))), None)
            if not hit or hit[0] == "us":
                break
            out += codes_in(hit[0])
            at = hit.end()
    return sorted(set(out))


# Work done with one's hands or in one room: "Remote, Worldwide" on these is an employer's slip.
_IN_PERSON = re.compile(
    r"\b(?:attendance officer|(?:truck|delivery|van|bus|cdl|taxi) driver|warehouse (?:worker|associate|operative|staff|picker|clerk)|forklift|cleaner|janitor|housekeep\w*|cook|(?:sous|head|line|pastry) chef|barista|bartender|waiter|waitress|"
    r"electrician|plumber|welder|carpenter|mechanic|hvac|machine operator|assembler|field technician|security guard|caregiver|home health aide|"
    r"dental (?:assistant|hygienist)|phlebotomist|hairdresser|stylist|lifeguard|groundskeeper|construction worker|labou?rer|site supervisor)\b", re.I)


def _english(text: str) -> bool:
    """A long post written in another language is for people in the countries that speak it."""
    words = re.findall(r"[a-zà-ÿ']+", text.lower()[:3000])
    return len(words) < 60 or sum(w in ("the", "and", "of", "to", "with", "for", "in", "you", "a") for w in words) > len(words) * 0.08


def open_to(*, remote: bool, location: str, source: str = "", title: str = "", text: str = "",
            market: str = "") -> list[str]:
    """market: the job's own market, for places known only by their city ("Bengaluru (Remote)")."""
    if not remote:
        return []
    location = location or ""
    # Hybrid means going in to an office, wherever the listing says "remote".
    if re.search(r"\bhybrid\b|\bon-?site\b", f"{location} {title}", re.I):
        return []
    named = codes_in(location) or [code for rx, code in _CITY_RES if rx.search(location)]
    body = (text or "").replace("’", "'")
    if named:
        # The post may say outright that it takes people from everywhere, or name more countries than its office's.
        if _TAKES_ALL.search(body) and not codes_in(title, sentence=True) and not _US_PLACES.search(title or "") \
                and not _IN_PERSON.search(title or "") and not _limited(body) and _english(body):
            return [WORLD]
        return sorted({*named, *(said_in(body, _ALSO_RE) if source in _CAREER_PAGES else ())})
    if market in ("india", "us"):
        return list(MARKET_CODES[market])
    if location and not re.search(r"\b(?:remote|worldwide|anywhere|global|home ?office)\b", location, re.I):
        return []  # a place we don't know
    if re.sub(r"\b(?:remote|worldwide|anywhere|globally|global|flexible|job|only|in|the|world|work|from|100%?)\b|[^\w]+", "",
              location, flags=re.I):
        return []  # "Berlin (Remote)", "Lagos, remote": a place we don't know the country of
    world = bool(_WORLD_RE.search(location)) or source in _LISTS_LIMITS or bool(_SAYS_WORLD.search(f"{title}\n{body}"))
    if not world or _limited(body):
        # Not open to everyone, or nobody says so. The title or the post may still name the places. A region in a title
        # ("Sales Engineer, EMEA") is where the customers are, so only countries count there.
        if source in _POSTS and (not _SAYS_REMOTE.search(body) or re.search(r"\bon-?\s?site\b|\bin-?office\b", body, re.I)):
            return []  # "Remote / Flexible" is what we write when a post doesn't say where the work is
        in_title = _NAME_RE.findall(_US_WORD.sub(" ", title or ""))
        return said_in(body) or sorted({_CODE[n.lower()] for n in in_title})
    if _IN_PERSON.search(title or ""):
        return []
    # "Account Executive (Argentina)", "Sales Manager, EMEA", "Director, NYC": the title knows better.
    if _US_PLACES.search(title or ""):
        return ["us"]
    in_title = codes_in(title, sentence=True)
    if in_title:
        return sorted(in_title)
    return [WORLD] if _english(body) else []


# ---------------------------------------------------------------- countries with their own pages

# slug -> (code, name in a sentence)
COUNTRIES: dict[str, tuple[str, str]] = {
    # The first ones are linked first. Most of ChatGPT's job questions come from Africa, South Asia and Europe.
    "philippines": ("ph", "the Philippines"), "nigeria": ("ng", "Nigeria"), "india": ("in", "India"),
    "kenya": ("ke", "Kenya"), "egypt": ("eg", "Egypt"), "pakistan": ("pk", "Pakistan"),
    "south-africa": ("za", "South Africa"), "ghana": ("gh", "Ghana"), "bangladesh": ("bd", "Bangladesh"),
    "indonesia": ("id", "Indonesia"), "nepal": ("np", "Nepal"), "sri-lanka": ("lk", "Sri Lanka"),
    "malaysia": ("my", "Malaysia"), "vietnam": ("vn", "Vietnam"), "thailand": ("th", "Thailand"),
    "singapore": ("sg", "Singapore"), "japan": ("jp", "Japan"),
    "brazil": ("br", "Brazil"), "mexico": ("mx", "Mexico"), "colombia": ("co", "Colombia"),
    "argentina": ("ar", "Argentina"), "peru": ("pe", "Peru"), "chile": ("cl", "Chile"), "ecuador": ("ec", "Ecuador"),
    "costa-rica": ("cr", "Costa Rica"), "dominican-republic": ("do", "the Dominican Republic"), "jamaica": ("jm", "Jamaica"),
    "united-arab-emirates": ("ae", "the UAE"), "saudi-arabia": ("sa", "Saudi Arabia"), "qatar": ("qa", "Qatar"),
    "jordan": ("jo", "Jordan"), "lebanon": ("lb", "Lebanon"), "israel": ("il", "Israel"), "turkey": ("tr", "Turkey"),
    "morocco": ("ma", "Morocco"), "tunisia": ("tn", "Tunisia"), "uganda": ("ug", "Uganda"), "tanzania": ("tz", "Tanzania"),
    "ethiopia": ("et", "Ethiopia"), "rwanda": ("rw", "Rwanda"), "cameroon": ("cm", "Cameroon"),
    "zambia": ("zm", "Zambia"), "zimbabwe": ("zw", "Zimbabwe"), "senegal": ("sn", "Senegal"),
    "united-kingdom": ("gb", "the UK"), "germany": ("de", "Germany"), "france": ("fr", "France"),
    "spain": ("es", "Spain"), "portugal": ("pt", "Portugal"), "italy": ("it", "Italy"),
    "netherlands": ("nl", "the Netherlands"), "ireland": ("ie", "Ireland"), "poland": ("pl", "Poland"),
    "romania": ("ro", "Romania"), "greece": ("gr", "Greece"), "serbia": ("rs", "Serbia"), "croatia": ("hr", "Croatia"),
    "czechia": ("cz", "Czechia"), "hungary": ("hu", "Hungary"), "bulgaria": ("bg", "Bulgaria"),
    "ukraine": ("ua", "Ukraine"), "canada": ("ca", "Canada"), "australia": ("au", "Australia"),
    "new-zealand": ("nz", "New Zealand"), "united-states": ("us", "the US"),
    "sweden": ("se", "Sweden"), "norway": ("no", "Norway"), "denmark": ("dk", "Denmark"), "finland": ("fi", "Finland"),
    "belgium": ("be", "Belgium"), "austria": ("at", "Austria"), "switzerland": ("ch", "Switzerland"),
    "slovakia": ("sk", "Slovakia"), "slovenia": ("si", "Slovenia"), "lithuania": ("lt", "Lithuania"), "latvia": ("lv", "Latvia"),
    "estonia": ("ee", "Estonia"), "cyprus": ("cy", "Cyprus"), "georgia": ("ge", "Georgia"), "armenia": ("am", "Armenia"),
    "kazakhstan": ("kz", "Kazakhstan"), "south-korea": ("kr", "South Korea"), "taiwan": ("tw", "Taiwan"),
    "hong-kong": ("hk", "Hong Kong"), "algeria": ("dz", "Algeria"), "uruguay": ("uy", "Uruguay"), "paraguay": ("py", "Paraguay"),
    "bolivia": ("bo", "Bolivia"), "venezuela": ("ve", "Venezuela"), "guatemala": ("gt", "Guatemala"), "panama": ("pa", "Panama"),
    "honduras": ("hn", "Honduras"), "el-salvador": ("sv", "El Salvador"),
}
MARKET_CODES = {"india": ("in",), "us": ("us",), "europe": EUROPE}


def codes_for(where: str) -> list[str]:
    """The jobs.open_to values that let someone there apply. where: a market, a country slug, or 'worldwide'."""
    if where == "worldwide":
        return [WORLD]
    codes = MARKET_CODES.get(where) or (COUNTRIES[where][0],)
    return [WORLD, *codes]


# Job titles people search for, slug -> (label, words in a title). The words are used by Postgres and
# Python alike, so only plain regular expressions; both add the word boundaries.
TITLES: dict[str, tuple[str, str]] = {
    "virtual-assistant": ("virtual assistant", r"virtual (?:\w+ ){0,3}assistant|va"),
    "customer-support": ("customer support", r"customer (?:support|service|care|experience)|(?:technical |product |it )?support (?:specialist|agent|representative|associate|engineer)|help ?desk"),
    "data-entry": ("data entry", r"data entry|encoder|transcription(?:ist)?|transcriber"),
    "ai-training": ("AI training", r"ai (?:\w+ ){0,3}train(?:er|ers|ing)|ai tutor|annotat(?:or|ors|ion)|(?:data|ai|llm|search|content) (?:label(?:l?er|l?ing)|evaluat(?:or|ion)|rater)"),
    "writer": ("writing and editing", r"(?:\w+)?writ(?:er|ers|ing)|copy ?editor|editor|proofreader"),
    "translator": ("translation", r"translat(?:or|ors|ion)|linguist|interpreter|locali[sz]ation"),
    "teacher": ("teaching and tutoring", r"tutor|teacher|instructor"),
    "social-media": ("social media", r"social media|community manager"),
    "graphic-design": ("graphic design", r"graphic|visual designer|illustrator"),
    "ui-ux-design": ("UI/UX design", r"ux|ui|product designer|web designer"),
    "video-editor": ("video editing", r"video (?:\w+ )?(?:editor|editing|producer|production)|motion (?:graphics|designer)"),
    "software-developer": ("software engineer and developer", r"(?:software|front-?end|back-?end|full[- ]?stack|web|mobile|ios|android|python|java|javascript|react|node|php|\.net|golang|ruby|wordpress|laravel) (?:\w+ )?(?:engineer|developer)|developer"),
    "devops": ("DevOps and cloud", r"devops|sre|site reliability|(?:cloud|platform|infrastructure) engineer"),
    "qa-tester": ("QA and testing", r"qa|quality assurance|tester|test engineer|sdet"),
    "data-analyst": ("data analyst", r"data (?:\w+ )?(?:analyst|analytics)|(?:bi|business intelligence|reporting) (?:analyst|developer)"),
    "data-engineer": ("data engineer", r"data (?:\w+ )?(?:engineer|architect)|etl developer|analytics engineer"),
    "product-manager": ("product manager", r"product (?:manager|owner)"),
    "project-manager": ("project manager", r"(?:project|program) (?:\w+ )?(?:manager|coordinator)"),
    "marketing": ("marketing", r"marketing|marketer|seo|media buyer|paid media|google ads|growth"),
    "sales": ("sales", r"sales|account executive|business development|appointment setter|sdr|bdr|closer"),
    "customer-success": ("customer success", r"customer success|account manager|client success"),
    "accountant": ("accounting and bookkeeping", r"accountant|accounting|bookkeep(?:er|ing)|accounts (?:payable|receivable)|payroll"),
    "executive-assistant": ("executive and admin assistant", r"(?:executive|administrative|admin|personal) assistant|office administrator"),
    "recruiter": ("recruiting and HR", r"recruit(?:er|ers|ment|ing)|talent (?:acquisition|sourcer|partner)|hr|human resources"),
    "operations": ("operations", r"operations"),
    # Exact titles inside the wider ones above.
    "content-writer": ("content writer and copywriter", r"(?:content|seo|technical|blog|creative) writer|copywriter|copywriting|content (?:creator|editor|strategist)"),
    "web-developer": ("web developer", r"(?:web|front-?end|frontend|wordpress|shopify|full[- ]?stack) (?:\w+ )?(?:engineer|developer)"),
    "backend-developer": ("backend developer", r"(?:back-?end|python|java|golang|go|node|node\.js|php|\.net|ruby|rust) (?:\w+ )?(?:engineer|developer)"),
    "frontend-developer": ("frontend developer", r"(?:front-?end|front end|react|angular|vue|ui) (?:\w+ )?(?:engineer|developer)"),
    "python-developer": ("Python developer", r"python (?:\w+ )?(?:engineer|developer)"),
    "java-developer": ("Java developer", r"java (?:\w+ )?(?:engineer|developer)"),
    "full-stack-developer": ("full stack developer", r"full[- ]?stack"),
    "mobile-developer": ("mobile app developer", r"(?:mobile|ios|android|flutter|react native) (?:\w+ )?(?:engineer|developer)"),
    "ai-engineer": ("AI and machine learning engineer", r"(?:ai|ml|machine learning|llm|genai|ai/ml) (?:\w+ )?(?:engineer|developer|scientist|researcher)"),
    "data-scientist": ("data scientist", r"data scientist"),
    "business-analyst": ("business analyst", r"business (?:\w+ )?analyst"),
    "financial-analyst": ("financial analyst", r"(?:financial|finance|fp&a) (?:\w+ )?analyst"),
    "bookkeeper": ("bookkeeper", r"bookkeep(?:er|ing)"),
    "technical-support": ("technical support", r"(?:technical|it|product|desktop) support|help ?desk"),
    "customer-service-representative": ("customer service representative", r"customer service|(?:call cent(?:er|re)|chat) (?:agent|support|representative)"),
    "sales-development": ("sales development and appointment setting", r"sales development|business development representative|sdr|bdr|appointment sett(?:er|ing)|lead gen(?:eration)?"),
    "account-executive": ("account executive", r"account executive"),
    "account-manager": ("account manager", r"account manager"),
    "digital-marketing": ("digital marketing", r"digital market(?:ing|er)|performance market(?:ing|er)|paid (?:media|social|search)|google ads|meta ads|ppc|media buyer"),
    "seo-specialist": ("SEO", r"seo"),
    "product-designer": ("product designer", r"product designer"),
    "security-engineer": ("cybersecurity", r"cyber ?security|(?:security|soc|infosec) (?:\w+ )?(?:engineer|analyst|specialist|architect)"),
    "mechanical-engineer": ("mechanical engineer", r"mechanical (?:\w+ )?engineer"),
    "electrical-engineer": ("electrical engineer", r"(?:electrical|electronics) (?:\w+ )?engineer"),
    "civil-engineer": ("civil engineer", r"(?:civil|structural) (?:\w+ )?engineer"),
    "nurse": ("nurse", r"nurse"),
    "legal": ("legal", r"lawyer|attorney|paralegal|legal|counsel"),
    "healthcare": ("healthcare and medical", r"nurse|medical|clinical|physician|doctor|healthcare|pharmacist|therapist"),
    "internship": ("internship", r"intern|interns|internship"),
    "entry-level": ("entry level", r"entry[- ]level|junior|jr|trainee|graduate|intern|internship|fresher"),
}
# Other names people give these pages, in an address: they lead to the page above.
ALIASES = {
    "software-engineer": "software-developer", "software-engineering": "software-developer", "full-stack-engineer": "full-stack-developer",
    "fullstack-developer": "full-stack-developer", "frontend-engineer": "frontend-developer", "front-end-developer": "frontend-developer",
    "backend-engineer": "backend-developer", "machine-learning-engineer": "ai-engineer", "devops-engineer": "devops", "cloud-engineer": "devops",
    "qa-engineer": "qa-tester", "android-developer": "mobile-developer", "ios-developer": "mobile-developer", "customer-service": "customer-service-representative",
    "customer-support-specialist": "customer-support", "customer-success-manager": "customer-success", "social-media-manager": "social-media",
    "graphic-designer": "graphic-design", "sales-development-representative": "sales-development", "security-analyst": "security-engineer",
    "cybersecurity": "security-engineer", "seo": "seo-specialist", "administrative-assistant": "executive-assistant", "internships": "internship",
    "freshers": "entry-level", "translation": "translator",
}
_TITLE_RES = {k: re.compile(rf"(?<!\w)(?:{p})(?!\w)", re.I) for k, (_, p) in TITLES.items()}


@lru_cache(maxsize=60_000)  # the counts are rebuilt every ten minutes over mostly the same titles
def title_kinds(title: str) -> tuple[str, ...]:
    return tuple(k for k, rx in _TITLE_RES.items() if rx.search(title or ""))


def title_sql(kind: str) -> str:
    """The same test for Postgres (~*)."""
    return rf"(^|\W)(?:{TITLES[kind][1]})($|\W)"


def typed(word: str) -> str:
    """The country page for a word someone typed as an address: 'India', 'southafrica', 'UK' -> its slug.
    'worldwide' for a country we have no page for, '' when it isn't a country at all."""
    key = re.sub(r"[^a-z]", "", (word or "").lower())
    codes = {re.sub(r"[^a-z]", "", n): c for n, c in _CODE.items() if n not in ("dubai", "london")}
    codes |= {"america": "us", "holland": "nl", "korea": "kr", "emirates": "ae", "britain": "gb", "greatbritain": "gb"}
    code = codes.get(key)
    if not code:
        return ""
    return next((slug for slug, (c, _) in COUNTRIES.items() if c == code), "worldwide")


def country(code: str) -> str:
    """'ph' -> 'the Philippines', 'no' -> 'Norway'."""
    named = {c: n for c, n in COUNTRIES.values()}
    return named.get(code) or (_NAMES[code][0].title() if code in _NAMES else "")


def name_of(code: str) -> str:
    """'US' -> 'United States', '' for a code we don't know."""
    names = _NAMES.get((code or "").lower())
    return names[0].title().replace(" And ", " and ") if names else ""


def who(open_to: Iterable[str], home: str = "") -> str:
    """'Anywhere in the world', 'India', 'Brazil, Chile and 12 more countries'. home: a code to name first when it is there."""
    codes = list(open_to or ())
    if WORLD in codes:
        return "Anywhere in the world"
    codes.sort(key=lambda c: c != home)
    names = [n.removeprefix("the ") for n in (country(c) for c in codes) if n]
    if len(names) <= 3:
        return ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else "".join(names)
    return f"{names[0]}, {names[1]} and {len(names) - 2} more countries"

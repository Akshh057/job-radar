"""Leave out work that is usually low paid when whole career pages are read (sonar.services.board_sync).

The owner's rule, 28 Dec 2026: good-paying jobs in tech, AI, data, management, finance and other in-demand
fields; not shop, delivery, kitchen, cleaning or care-assistant work. Most employers don't publish pay, so this
goes by title. A title that names skilled or managing work is kept even if it also has a low-paid word in it
("Retail Data Analyst", "Delivery Manager", "Food Scientist").
"""

from __future__ import annotations

import re

_SKILLED = re.compile(
    r"\b(?:engineer(?:ing)?|developer|programmer|(?:information|cyber|program|it|cloud|network|facility) security|(?:extended )?warehouse management|"
    r"data warehouse|sap|swe|architect|scientist|analysts?|analytics|data (?:scien|engineer|analy)\w*|software|devops|sre|cyber\w*|"
    r"product (?:manager|owner|designer|lead)|(?:program|project|portfolio|account|marketing|finance|engineering|sales|regional|area|district|"
    r"category|brand|hr|supply chain|logistics|procurement|quality|risk|delivery|service delivery|general|plant|construction|clinical|nurse|"
    r"nursing|case|practice|business|people|talent|it|communications?|content|growth|partner\w*|customer success|development) (?:manager|management|"
    r"director|lead|head)|directors?|vice president|vp|head of|chief|consultants?|controller|accountants?|auditor|actuar\w+|attorney|"
    r"counsel|lawyer|solicitor|physicians?|surgeon|dentist|psychiatrist|psychologist|pharmacist|veterinarian|registered nurse|nurse practitioner|"
    r"(?:physical|occupational|speech\w*) therapist|recruiter|designer|virtual assistant|researcher|professor|economist|underwriter|strategist|electrician|"
    r"ing[eé]nieur\w*|ingenieur\w*|entwickler\w*|desarrollador\w*|chef de projet|directeur|berater\w*|responsable (?:de projet|commercial\w*))\b", re.I)

_LOW = re.compile(
    r"\b(?:cashiers?|baristas?|crew members?|team members?|dishwashers?|busser|(?:line|prep|fry|grill)? ?cooks?|kitchen (?:porter|assistant|staff|"
    r"hand|helper|team\w*)|waiters?|waitress(?:es)?|waiting staff|servers?|bartenders?|bar (?:staff|tender|back)|hosts?|hostess|food (?:runner|"
    r"prep\w*|service)|fast food|deli|baker|bakery|sandwich|pizza\w*|catering assistant|chef de rang|commis|"
    r"delivery (?:drivers?|riders?|associate|boy|executive)|drivers?|couriers?|chauffeurs?|movers?|loaders?|unloader|"
    r"warehouse|pickers?|packers?|packing|forklift|stockers?|stock (?:associate|assistant|clerk)|shelf|material handlers?|assemblers?|"
    r"janitor\w*|cleaners?|cleaning|custodian|housekeep\w*|housekeeper|room attendants?|laundry|porter|maids?|groundskeep\w*|landscap\w* (?:laborer|crew)|"
    r"car wash|lube|tire tech\w*|general service technician|parking|valet|attendants?|labou?rers?|helpers?|handyman|"
    r"(?:retail|store|shop|sales|customer service|front end|fitting room|beauty|key ?holder)[ -]*(?:floor )?(?:associates?|assistants?|clerks?|"
    r"staff|workers?|advis[oe]rs?|key ?holders?)|key ?holders?|merchandis(?:er|ers|ing)|demonstrators?|brand ambassadors?|promoters?|"
    r"shop manager|store manager|assistant (?:store |restaurant |shop )managers?|assistant managers?(?= *(?:$|[(\d]|- *(?:distribution|store|restaurant)))|shift (?:lead\w*|manager|supervisor|runner)|"
    r"care (?:assistants?|workers?|givers?)|caregivers?|(?:home|personal|health ?care|nursing) (?:care )?(?:aides?|assistants?|attendants?)|"
    r"cna|(?:certified )?nurs(?:e|ing)['’]?s? (?:aides?|assistants?)|direct support (?:professional|staff)|support workers?|companions?|baby ?sitters?|nann(?:y|ies)|child ?care|daycare|"
    r"behavior technicians?|rbt|security (?:guards?|officers?)|guards?|door supervisor|life ?guards?|"
    r"personal trainers?|fitness (?:counsel\w+|instructor|coach)|receptionists?|data entry|tele ?call(?:er|ers|ing)|telemarket\w*|"
    r"canvass\w*|door[- ]to[- ]door|seasonal|field interviewer|test drivers?|data collection|volunteers?|crossing guard|usher|"
    r"cookie|scooper|sorter|machine operators?|production (?:workers?|operators?|associates?)|"
    # French, German, Dutch, Spanish, Italian, Danish shop, kitchen, cleaning and care work
    r"employ[eé]s? (?:de |commercia\w+|polyvalent\w*|libre)\w*|h[oô]tes?(?:se)? de caisse|caissi[eè]re?|vendeu(?:r|se)\w*|boucher\w*|boulang\w+|"
    r"p[aâ]tissi\w+|poissonni\w+|serveu(?:r|se)\w*|cuisini\w+|plongeu\w+|pr[eé]parateu\w+|livreu\w+|chauffeu\w+|conducteu\w+|"
    r"agent (?:d'entretien|de s[eé]curit[eé]|de propret[eé]|polyvalent)|aide(?:s)?[- ](?:soignant\w*|m[eé]nag\w+|[aà] domicile)|"
    r"garde d['’]enfants?|baby[- ]sit\w*|auxiliaire de vie|job [eé]tudiant|manutentionnaire\w*|magasinier\w*|"
    r"verk[aä]ufer\w*|mitarbeiter\w* (?:im |in |f[uü]r )?(?:den )?(?:verkauf|filiale|lager|kasse|service|reinigung|k[uü]che)|kassierer\w*|aushilfe\w*|"
    r"haushaltshilfe\w*|alltagsbegleit\w*|reinigungs\w+|k[uü]chenhilfe\w*|servicekraft|servicemitarbeiter\w*|koch|k[oö]chin|lagermitarbeiter\w*|"
    r"lagerist\w*|kommissionierer\w*|fahrer\w*|zusteller\w*|minijob\w*|"
    r"winkelmedewerk\w*|verkoopmedewerk\w*|verkoper\w*|vakkenvuller\w*|schoonma\w+|keukenhulp|medewerker (?:restaurant|winkel|bediening|keuken)|bezorg\w+|"
    r"camarer\w+|cociner\w+|dependient\w+|repartidor\w*|limpieza|mozo|cajer\w+|commess\w+|camerier\w+|s[aæ]lger\w*|butiks\w*)\b", re.I)


def low_paid(title: str) -> bool:
    t = title or ""
    return bool(_LOW.search(t)) and not _SKILLED.search(t)

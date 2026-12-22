"""Does a job sponsor work visas? Read from the posting's own words, never guessed.

'yes'  the posting offers sponsorship ("Visa sponsorship: We do sponsor visas!")
'no'   it rules it out ("must be authorized to work in the US without sponsorship")
''     it doesn't say

A "no" anywhere wins, except the common honest hedge "we do sponsor visas, but not for every role".
"Sponsor" also means executive sponsors and company-sponsored lunches, so the sentence has to be
about visas, immigration or permission to work.
"""

from __future__ import annotations

import re

YES, NO = "yes", "no"

_TOPIC = re.compile(r"\bvisas?\b|\bh-?1-?b\b|\bimmigration\b|work authori[sz]ation|authori[sz]ed to work|right to work|"
                    r"\bwork permits?\b|\bsponsorship\b|\bgreen card\b|\b(?:stem[- ]?)?opt\b.{0,20}\bcpt\b|\bo-1\b|\btn visa\b", re.I)
_SPONSOR = re.compile(r"sponsor|h-?1-?b|\bvisas?\b", re.I)
_NO = re.compile(
    r"\b(?:not|cannot|can't|can’t|won't|won’t|don't|don’t|doesn't|doesn’t|isn't|isn’t|aren't|aren’t|unable|never|neither|nor|no|without|ineligible|"
    r"unavailable|only)\b[^.;]{0,130}(?:sponsor|visa|h-?1-?b)|"
    r"(?:sponsorship|sponsor|visas?|h-?1-?b)[^.;]{0,90}\b(?:not|cannot|can't|can’t|won't|won’t|unable|unavailable|no|isn't|isn’t|n/a|"
    r"ineligible)\b|"
    r"\b(?:u\.?s\.? citizens?(?:hip)?|green card holders?)\b[^.;]{0,30}\b(?:only|required|must)\b", re.I)
_YES = re.compile(
    r"\bwe (?:do |can |will |are able to |are happy to |are open to |also |gladly )*(?:offer |provide |support |consider )?"
    r"(?:h-?1-?b |visa |immigration |work visa )*sponsor|"
    r"\b(?:offers?|provides?|providing|offering|supports?|includes?|including|open to|happy to|able to|will|can|willing to)\b[^.;]{0,50}"
    r"(?:(?:visa|h-?1-?b|immigration|green card|work permit)[^.;]{0,25}(?:sponsor\w*|support|assistance|transfers?)|sponsor[^.;]{0,30}(?:visa|h-?1-?b))|"
    r"(?:visa|h-?1-?b|immigration|green card)[^.;:]{0,25}(?:sponsorship|support|assistance|transfers?)(?: is| are)?\s*(?:[:\-–]\s*(?:yes|available|offered|provided)|"
    r"\s*(?:is |are )?(?:available|offered|provided|possible|considered|supported))|"
    r"\bwill(?:ing to)? sponsor\b|\b(?:open|happy) to sponsoring\b|^\W*visa sponsorship (?:&|and) relocation|\bVISA\b(?=\s*\|)|\bsponsors visas?\b|\bvisa sponsorship:\s*(?:we do|yes)|\brelocation (?:and|&|/) (?:visa|immigration)", re.I)
_HEDGE = re.compile(r"\bwe do (?:currently )?sponsor visas?\b|\bwe sponsor visas?\b|\bdo(?:es)? sponsor (?:work )?visas?\b", re.I)


def _sentences(text: str):
    for line in re.split(r"[\n\r•]+", (text or "")[:20000]):
        line = re.sub(r"\bU\.S\.(?:A\.)?", "US", line)
        yield from re.split(r"(?<=[.!?;])\s+", line)


# Jobs that are about visas (immigration paralegal, global mobility) talk about them all day.
_VISA_WORK = re.compile(r"immigration|paralegal|attorney|lawyer|global mobility|talent mobil|people support|sponsorship|partnership|event|clinical", re.I)
# "Will you require sponsorship?" and "must not require" say what the applicant needs, not what is offered.
_ASKED = re.compile(r"\brequir\w*[^.;]{0,40}(?:sponsor|visa)", re.I)
_LISTED_NO = re.compile(r"sponsorship (?:is )?available\s*[?:]\s*no\b|sponsorship\s*[?:]\s*no\b", re.I)


def offers(text: str, title: str = "") -> str:
    """'yes', 'no' or '' for one posting."""
    if not _SPONSOR.search(text or ""):
        return ""
    yes, no = False, bool(_LISTED_NO.search(text))
    for x in _sentences(text):
        if not _SPONSOR.search(x) or not _TOPIC.search(x):
            continue
        if _HEDGE.search(x) and not re.search(r"\bnot sponsor|n[o']t (?:currently )?sponsor", x, re.I):
            return YES
        if x.strip().endswith("?"):  # an application form's question, not an answer
            continue
        if _NO.search(x):
            no = True
        elif _YES.search(x) and not _ASKED.search(x) and not _VISA_WORK.search(title):
            yes = True
    return NO if no else YES if yes else ""

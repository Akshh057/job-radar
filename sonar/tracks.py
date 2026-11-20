"""Kinds of tech work, read from a job title, so a full-stack developer isn't sent QA,
SAP, embedded or hardware roles just because they all say "engineer".

A job can show several kinds ("Embedded Software Engineer" is software and embedded).
Specialist kinds (QA, ERP platforms, hardware, support, management...) are exclusive:
a job showing one of them fits only people who picked it, whatever else the title says.
"""

from __future__ import annotations

import re

# key -> (label shown to people, title pattern)
TRACKS: dict[str, tuple[str, str]] = {
    "web": ("Full-stack, frontend or backend", r"full[\s-]?stack|front[\s-]?end|back[\s-]?end|\bweb\b|\breact\b|\bnode(\.?js)?\b|"
                                               r"\bangular\b|\bvue\b|\bnext\.?js\b|\bdjango\b|\bgolang\b|\bjava\b|\bpython developer|"
                                               r"\bsoftware (engineer|developer|development engineer)|\bsde\s?(i{1,3}|[1-3])?\b|"
                                               r"\bapplication developer|\bapi\b|\bplatform engineer"),
    "mobile": ("Mobile apps", r"\bandroid\b|\bios\b|react native|\bflutter\b|\bmobile\b|\bkotlin\b|\bswift\b"),
    "ai": ("AI, ML and data", r"\bai\b|\bml\b|machine learning|deep learning|\bllm|gen\s?ai|\bnlp\b|computer vision|"
                              r"data (scientist|engineer)|\bmlops\b|\bapplied scientist"),
    "devops": ("DevOps, SRE and cloud", r"devops|\bsre\b|site reliability|\binfra(structure)?\b|\bcloud\b|kubernetes|"
                                        r"\bnetwork\b|systems? engineer|\bplatform\b"),
    "qa": ("QA and testing", r"\bqa\b|quality|\btest(er|ing)?\b|\bsdet\b|validation|verification"),
    "security": ("Security", r"security|vulnerability|\bappsec\b|threat|penetration|\bsoc\b|identity"),
    "erp": ("SAP, Salesforce and other platforms", r"\bsap\b|\babap\b|s/4|\bhana\b|\bodoo\b|salesforce|servicenow|workday|"
                                                    r"\bstibo\b|opentext|exstream|teamcenter|apriso|\bmes\b|power apps|"
                                                    r"power automate|dynamics 365|oracle (apps|ebs|fusion)|base24|\brpa\b|"
                                                    r"uipath|\bpega\b|guidewire|mulesoft|business (technology|systems?) engineer"),
    "hardware": ("Embedded, hardware and core engineering",
                 r"hardware|embedded|firmware|electrical|electronics|mechanical|hydraulic|\bplc\b|automotive|airbag|"
                 r"power systems|controls? design|optical|solder|\bsmt\b|maintenance|field service|\bhil\b|\bmil\b|"
                 r"\bsil\b|\bbms\b|\badas\b|\bqnx\b|\bvlsi\b|\basic\b|\bfpga\b|\brf\b|\bcad\b|purchasing|lab engineer|"
                 r"process engineer|manufacturing|diagnostic|\bpcb\b|\bmbd\b|\bev\b|shift|industr(y|ial) automation"),
    "support": ("Support, solutions and customer engineering",
                r"support engineer|technical services|solutions? engineer|customer (success|engineer)|forward deployed|"
                r"\bfde\b|demo engineer|sales engineer|implementation|pre-?sales|application engineering"),
    "management": ("Engineering management", r"\bmanager\b|\bhead of\b|\bdirector\b|\bvp\b|\bmgr\b|engineering lead|project manage"),
    "research": ("Research", r"research"),
}
EXCLUSIVE = {"qa", "security", "erp", "hardware", "support", "management", "research"}
_RX = {k: re.compile(rx, re.I) for k, (_, rx) in TRACKS.items()}
LABELS = {k: label for k, (label, _) in TRACKS.items()}
TECH_CATEGORIES = ("software", "data")
_NOT_TECH = re.compile(r"recruit|sourcer|talent|\bhr\b|clinical|accountant|\bsales (executive|manager)\b", re.I)


def _clean(title: str) -> str:
    return re.sub(r"[_/]+", " ", title or "")  # "IN_RBIC_PLC" and "QA/Tester" read as separate words


def job_tracks(title: str) -> set[str]:
    t = _clean(title)
    return {k for k, rx in _RX.items() if rx.search(t)}


def infer_tracks(resume_text: str, summary: str = "") -> list[str]:
    """A person's kinds of work from their resume when they haven't picked any. The summary
    and the top of the resume say what they do; specialist kinds need to show up repeatedly,
    so one "wrote tests" bullet doesn't make a developer a QA engineer."""
    head = f"{summary}\n{(resume_text or '')[:1500]}"
    body = resume_text or ""
    out = []
    for k, rx in _RX.items():
        if k in EXCLUSIVE:
            if len(rx.findall(head)) >= 2 or len(rx.findall(body)) >= 5:
                out.append(k)
        elif rx.search(head) or len(rx.findall(body)) >= 2:
            out.append(k)
    return out


def blocked(job_title: str, role_category: str, person_tracks: list[str], hidden_words: list[str]) -> str:
    """Why this job isn't this person's kind of work, or '' if it is."""
    title = _clean(job_title)
    for w in hidden_words or []:
        if w and re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", title, re.I):
            return f"you hid '{w}'"
    if role_category not in TECH_CATEGORIES or not person_tracks:
        return ""
    if _NOT_TECH.search(title):
        return "not a tech role"
    jt = job_tracks(title)
    mine = set(person_tracks)
    extra = (jt & EXCLUSIVE) - mine
    if extra:
        return f"{LABELS[sorted(extra)[0]].split(',')[0].lower()} role"
    if jt and not (jt & mine):
        return "different kind of work"
    return ""

"""Holistic career & job profile analysis from resume work history and job descriptions.

Matching must not rely on flat technology keywords or only what a user clicked in a form:
- A Frontend Engineer who wrote "Node.js" in their Skills list is still a Frontend Engineer,
  not a Backend / Node.js Developer.
- What matters is the combination of:
    1. Career discipline / specialization (frontend vs backend vs fullstack vs AI/mobile/devops/etc.)
       inferred from actual job titles, experience bullets and projects (not the skills dump).
    2. Actual work & responsibilities done throughout their career (work themes: UI & design
       systems, APIs & microservices, distributed systems, web performance, LLM/AI features,
       analytics & dashboards, product strategy, etc.).
    3. Industry / business domains worked in (fintech, e-commerce, B2B SaaS, healthtech, etc.).
    4. Technologies used — separating *core* skills proven in actual work/projects from
       *secondary* skills merely listed in a skills section or form.

This module works deterministically in microseconds (no LLM calls), so it powers instant
matching on upload/save, career-board ingestion, and offline/fallback operation. When AI
parsing runs (sonar.ai.parse_resume / extract_job), AI-extracted fields are merged with
these deterministic signals into Profile.career_profile and Job.work_profile.
"""

from __future__ import annotations

import re
from typing import Any

from sonar import skills as skill_catalog
from sonar import tracks as kinds
from sonar.ai import ROLE_CATEGORIES

# ---------------------------------------------------------------- domains

# Canonical domain key -> (human label shown in match reasons, regex)
DOMAINS: dict[str, tuple[str, str]] = {
    "fintech": (
        "fintech",
        r"\bfintech\b|\bpayments?\b|\bpayment gateway|\bbanking\b|\blending\b|\bupi\b|\bbroking\b|"
        r"\btrading\b|\bwealth\s?tech|\binsurtech\b|\binsurance\b|\bcredit card|\bcheckout\b|"
        r"\bbilling\b|\bledger\b|\bkyc\b|\bsettlement|\breconciliation\b|\brazorpay\b|\bstripe\b|"
        r"\bzerodha\b|\bangel\s?one\b|\bphonepe\b|\bpaytm\b|\bgroww\b|\bpayu\b|\bcred\b|\bplaid\b|\bvisa\b|\bmastercard\b",
    ),
    "ecommerce": (
        "e-commerce",
        r"\be-?commerce\b|\bmarketplace\b|\bretail\b|\bd2c\b|\bstorefront\b|\bshopping cart\b|"
        r"\bquick commerce\b|\bshopify\b|\bflipkart\b|\bmyntra\b|\bmeesho\b|\bnykaa\b|\bblinkit\b|"
        r"\bzepto\b|\bswiggy\b|\bzomato\b|\binstamart\b|\border management\b|\bcatalog(?:ue)?\b",
    ),
    "saas_b2b": (
        "B2B SaaS",
        r"\bsaas\b|\bb2b\b|\bmulti-?tenant\b|\benterprise software\b|\bcrm\b|\bworkflow automation\b|"
        r"\bsubscription billing\b|\bsalesforce\b|\bhubspot\b|\bfreshworks\b|\bzoho\b|\batlassian\b|\bpostman\b|\bchargebee\b",
    ),
    "ai_llm": (
        "AI / LLM",
        r"\bgen(?:erative)?\s?ai\b|\bllms?\b|\blarge language model|\brag\b|\bai agents?\b|\bvector db\b|"
        r"\bvector database|\bembeddings?\b|\blangchain\b|\bopenai\b|\banthropic\b|\bgemini api\b|"
        r"\bfine-?tun(?:e|ing)\b|\bcomputer vision\b|\bnlp\b|\bmachine learning platform\b",
    ),
    "devtools_infra": (
        "devtools & infra",
        r"\bdevtools\b|\bdeveloper tools?\b|\bdeveloper platform|\bobservability\b|\btelemetry\b|"
        r"\bapi gateway\b|\bci/cd\b|\bcloud platform\b|\bdatabase engine|\bmonitoring platform|"
        r"\bsdk\b|\bcli tool|\bdatadog\b|\bcloudflare\b|\bvercel\b|\bsupabase\b|\bhashicorp\b",
    ),
    "consumer_social": (
        "consumer apps",
        r"\bconsumer (?:app|product|internet|tech)|\bsocial (?:media|network|app)\b|\bmessaging app|"
        r"\bcreator economy\b|\bstreaming platform\b|\bvideo streaming\b|\bcontent feed\b|\bshort video\b|"
        r"\bdating app\b|\bcommunity platform\b",
    ),
    "healthtech": (
        "healthtech",
        r"\bhealth\s?tech\b|\bhealthcare\b|\bclinical\b|\bmedical\b|\bpharma(?:ceutical)?\b|"
        r"\bbiotech\b|\btelemedicine\b|\behr\b|\bdiagnostics?\b|\bhospital\b|\bpatient care\b|\bpracto\b|\b1mg\b",
    ),
    "edtech": (
        "edtech",
        r"\bed\s?tech\b|\blearning platform\b|\blms\b|\bonline courses?\b|\btutoring\b|"
        r"\bcurriculum\b|\bstudent learning\b|\bunacademy\b|\bphysicswallah\b|\bscaler\b|\bcoursera\b|\bduolingo\b",
    ),
    "logistics_mobility": (
        "logistics & mobility",
        r"\blogistics\b|\bsupply chain\b|\bfleet\b|\blast[- ]mile\b|\bdelivery routing\b|"
        r"\bdispatch\b|\bwarehouse\b|\bride[- ]hailing\b|\bmobility\b|\bgeofencing\b|\buber\b|"
        r"\bola\b|\bporter\b|\bdelhivery\b|\bshiprocket\b|\brapido\b",
    ),
    "cybersecurity": (
        "cybersecurity",
        r"\bcyber\s?security\b|\binfosec\b|\bzero trust\b|\bthreat detection\b|\bappsec\b|"
        r"\bvulnerability\b|\bpenetration test|\bidentity and access\b|\bsiem\b|\bcrowdstrike\b|\bpalo alto\b|\bzscaler\b",
    ),
    "gaming_media": (
        "gaming & media",
        r"\bgaming\b|\bgame engine\b|\bunity3d?\b|\bunreal engine\b|\besports\b|\bad\s?tech\b|"
        r"\bprogrammatic ads?\b|\bott\b|\bmedia streaming\b|\bdream11\b|\bmpl\b|\bhotstar\b",
    ),
    "web3_crypto": (
        "web3 & crypto",
        r"\bweb3\b|\bblockchain\b|\bsmart contracts?\b|\bsolidity\b|\bdefi\b|\bcrypto(?:currency)?\b|\bethereum\b|\bsolana\b",
    ),
    "travel_hospitality": (
        "travel & hospitality",
        r"\btravel\s?tech\b|\bhospitality\b|\bflight booking\b|\bhotel booking\b|\bairbnb\b|"
        r"\bmakemytrip\b|\bgoibibo\b|\boyo\b|\bixigo\b|\bbooking\.com\b|\bexpedia\b",
    ),
    "proptech": (
        "proptech",
        r"\bprop\s?tech\b|\breal estate\b|\bproperty management\b|\bhousing platform|\bnobroker\b|\bmagicbricks\b",
    ),
}
DOMAIN_LABELS: dict[str, str] = {k: label for k, (label, _) in DOMAINS.items()}
_DOMAIN_RX = {k: re.compile(rx, re.I) for k, (_, rx) in DOMAINS.items()}

# ---------------------------------------------------------------- work themes

# Concrete kinds of actual work / responsibilities done in a career or required by a role.
# Deliberately focuses on *what people build/do*, not isolated tool buzzwords.
WORK_THEMES: dict[str, tuple[str, str]] = {
    # Frontend & UI
    "ui_components": (
        "UI & design systems",
        r"\bdesign systems?\b|\bcomponent librar(?:y|ies)\b|\breusable components?\b|\bui components?\b|"
        r"\bstorybook\b|\baccessibility\b|\ba11y\b|\bwcag\b|\bresponsive (?:ui|design|web|layouts?)\b|"
        r"\bpixel[- ]perfect\b|\bfigma to (?:code|react|html)\b|\buser interfaces?\b|\bfront[- ]?end ui\b|"
        r"\bdashboard ui\b|\bui(?:/ux)? (?:development|implementation|engineering)\b",
    ),
    "frontend_architecture": (
        "frontend architecture",
        r"\bfront[- ]?end (?:architecture|engineering|application|app|development|platform)\b|"
        r"\bmicro[- ]?frontends?\b|\bstate management\b|\bredux\b|\bzustand\b|\bclient[- ]side\b|"
        r"\bssr\b|\bserver[- ]side rendering\b|\bsingle[- ]page app|\bspa\b|\bbrowser\b|"
        r"\breact (?:app|application|dashboard|frontend|components?|native)\b|\bnext\.?js\b|"
        r"\bangular (?:app|frontend)\b|\bvue\.?js\b|\bsvelte\b",
    ),
    "web_performance": (
        "web performance",
        r"\bcore web vitals?\b|\blcp\b|\bcls\b|\bfcp\b|\bbundle (?:size|optimi[sz]ation)\b|"
        r"\blazy load(?:ing)?\b|\bcode splitting\b|\bpage load (?:time|speed)\b|\brendering performance\b|"
        r"\bweb performance\b|\blighthouse\b|\bseo optimi[sz]ation\b",
    ),
    "interactive_viz": (
        "interactive dashboards & viz",
        r"\bdata visuali[sz]ation\b|\binteractive (?:charts?|graphs?|dashboards?|canvas|editor)\b|"
        r"\bd3\.?js\b|\bwebgl\b|\bthree\.?js\b|\bcanvas\b|\bhighcharts\b|\brecharts\b|\bchart\.?js\b|"
        r"\breal[- ]time (?:dashboard|updates?|collaboration|editor)\b",
    ),
    # Backend & Systems
    "api_microservices": (
        "APIs & microservices",
        r"\bmicroservices?\b|\brest(?:ful)? apis?\b|\bgraphql apis?\b|\bgrpc\b|\bbackend services?\b|"
        r"\bserver[- ]side\b|\bapi (?:design|development|gateway|endpoints?|architecture)\b|"
        r"\bwebhooks?\b|\brate limit(?:ing|er)\b|\bauthentication\b|\brbac\b|\boauth\b|"
        r"\b(?:built|designed|developed|architected|maintained|owned)\b.{0,40}\b(?:apis?|backend|services?)\b",
    ),
    "distributed_systems": (
        "distributed systems & queues",
        r"\bdistributed systems?\b|\bevent[- ]driven\b|\bmessage queues?\b|\bkafka\b|\brabbitmq\b|"
        r"\bsqs\b|\bpubsub\b|\bpub/sub\b|\bbackground (?:workers?|jobs?)\b|\bhigh[- ]?throughput\b|"
        r"\blow[- ]?latency\b|\bconcurrency\b|\bfault[- ]?toleran|\bscalability\b|\bmillion(?:s)? (?:of )?(?:requests?|events?)\b|"
        r"\basync(?:hronous)? processing\b|\bworker queues?\b",
    ),
    "databases_storage": (
        "databases & caching",
        r"\bschema design\b|\bquery optimi[sz]ation\b|\bdatabase (?:design|optimi[sz]ation|migrations?|indexing|sharding|tuning)\b|"
        r"\bdata model(?:ing|ling)\b|\bcaching (?:layer|strategy)\b|\bredis\b|\bmemcached\b|"
        r"\bpostgres(?:ql)?\b|\bmysql\b|\bmongodb\b|\bdynamodb\b|\belasticsearch\b|\bcassandra\b",
    ),
    "payments_integrations": (
        "payments & integrations",
        r"\bpayment (?:gateway|flow|integration|processing|checkout)\b|\bbilling system|\bsubscription|\binvoicing\b|"
        r"\bledger\b|\bsettlement\b|\breconciliation\b|\bthird[- ]party (?:api )?integrations?\b|\bstripe\b|\brazorpay\b",
    ),
    # Full-stack / Product Engineering
    "end_to_end_product": (
        "end-to-end product engineering",
        r"\bend[- ]to[- ]end\b|\bfull[- ]?stack\b|\b0[- ]to[- ]1\b|\bzero[- ]to[- ]one\b|\bfounding engineer\b|"
        r"\bproduct engineer\b|\bweb products?\b|\bshipped (?:features?|products?)\b|\bfrom scratch\b|"
        r"\bfrontend and backend\b|\bboth frontend and backend\b",
    ),
    # Mobile
    "mobile_apps": (
        "mobile app development",
        r"\bmobile apps?\b|\bandroid (?:app|development|engineer)\b|\bios (?:app|development|engineer)\b|"
        r"\breact native\b|\bflutter\b|\bswiftui\b|\bjetpack compose\b|\bapp store\b|\bplay store\b|"
        r"\bpush notifications?\b|\boffline[- ]first\b",
    ),
    # AI / ML / Data
    "llm_agents": (
        "LLM & AI features",
        r"\bllms?\b|\bllm features?\b|\brag\b|\bai agents?\b|\bprompt engineering\b|\bstructured output\b|"
        r"\bfunction calling\b|\btool calling\b|\bvector search\b|\bsemantic search\b|\bembeddings?\b|"
        r"\blangchain\b|\bopenai\b|\bgenerative ai\b|\bgen\s?ai\b|\bchatbot\b|\bevals?\b",
    ),
    "ml_modeling": (
        "ML modeling & inference",
        r"\btrain(?:ed|ing) (?:ml |machine learning |deep learning )?models?\b|\bmodel (?:training|deployment|inference|serving|evaluation)\b|"
        r"\bfeature engineering\b|\brecommendation (?:system|engine)\b|\branking model|\bclassification\b|"
        r"\bforecasting model|\bcomputer vision\b|\bnlp\b|\bpytorch\b|\btensorflow\b|\bscikit-learn\b|\bxgboost\b",
    ),
    "data_pipelines": (
        "data pipelines & warehousing",
        r"\betl\b|\belt\b|\bdata pipelines?\b|\bdata warehous(?:e|ing)\b|\bdata lake|\bairflow\b|"
        r"\bdbt\b|\bspark\b|\bpyspark\b|\bsnowflake\b|\bbigquery\b|\bredshift\b|\bstreaming ingestion\b|"
        r"\bdata engineering\b|\bcdc\b",
    ),
    "bi_analytics": (
        "analytics & dashboards",
        r"\bfunnel analysis\b|\bcohort analysis\b|\bretention analysis\b|\ba/b test(?:ing|s)?\b|"
        r"\bexperimentation\b|\bbusiness intelligence\b|\bkpi(?:s)?\b|\bmetrics? dashboard|\btableau\b|"
        r"\bpower bi\b|\blooker\b|\bmetabase\b|\bproduct analytics\b|\bdata analysis\b|\broot cause analysis\b|\bexcel model",
    ),
    # DevOps / Cloud / Infra
    "cloud_infra": (
        "cloud & DevOps infrastructure",
        r"\bterraform\b|\binfrastructure as code\b|\biac\b|\bkubernetes\b|\bk8s\b|\bhelm\b|"
        r"\bci/cd pipelines?\b|\bdeployment pipelines?\b|\bauto[- ]?scaling\b|\bcloud infrastructure\b|"
        r"\baws (?:eks|ecs|lambda|vpc|iam|cloudformation)\b|\bcontaineri[sz]ation\b|\bdevops\b",
    ),
    "sre_reliability": (
        "SRE & observability",
        r"\bsite reliability\b|\bsre\b|\bobservability\b|\bprometheus\b|\bgrafana\b|\bdatadog\b|"
        r"\bincident response\b|\bon[- ]call\b|\bsla(?:s)?\b|\bslo(?:s)?\b|\buptime\b|\bload balancing\b|"
        r"\bmonitoring and alerting\b|\binfra(?:structure)? cost\b",
    ),
    # QA / Security / Hardware
    "test_automation": (
        "QA & test automation",
        r"\btest automation\b|\bautomated test(?:s|ing)\b|\be2e test(?:s|ing)\b|\bregression test(?:s|ing)\b|"
        r"\bqa (?:engineer|lead|automation|strategy)\b|\btest plans?\b|\btest cases?\b|\bsdet\b|"
        r"\bselenium\b|\bcypress\b|\bplaywright\b|\bload test(?:s|ing)\b|\bjmeter\b",
    ),
    "app_security": (
        "application & cloud security",
        r"\bpenetration test(?:ing)?\b|\bvulnerability (?:assessment|management)\b|\bappsec\b|"
        r"\bthreat model(?:ing|ling)\b|\bsecurity audit|\bsoc\s?2\b|\bowasp\b|\biam\b|\bdevsecops\b",
    ),
    "embedded_firmware": (
        "embedded & hardware systems",
        r"\bfirmware\b|\brtos\b|\bmicrocontroller|\bembedded (?:c|c\+\+|linux|systems?|software)\b|"
        r"\bpcb\b|\bfpga\b|\bvlsi\b|\bverilog\b|\bcan bus\b|\bspi\b|\bi2c\b|\bplc\b|\bhardware bring[- ]?up\b",
    ),
    # Product / Design / Business / Ops / Finance / HR
    "product_strategy": (
        "product strategy & roadmaps",
        r"\bprd(?:s)?\b|\bproduct roadmap\b|\buser discovery\b|\bfeature launches?\b|\bprioriti[sz]ation\b|"
        r"\bproduct lifecycle\b|\bproduct management\b|\buser stories\b|\bstakeholder alignment\b|"
        r"\bgo[- ]to[- ]market\b|\bgtm\b|\bproduct metrics?\b",
    ),
    "ux_product_design": (
        "UX research & product design",
        r"\buser research\b|\bwirefram(?:e|es|ing)\b|\bprototyp(?:e|es|ing)\b|\busability test(?:ing)?\b|"
        r"\bvisual design\b|\binteraction design\b|\buser flows?\b|\bproduct design\b|\bui/ux design\b|"
        r"\binformation architecture\b|\bdesign thinking\b",
    ),
    "growth_marketing": (
        "growth & digital marketing",
        r"\bperformance marketing\b|\bpaid acquisition\b|\bseo\b|\bsem\b|\bgoogle ads\b|\bmeta ads\b|"
        r"\bconversion rate\b|\bcro\b|\bcampaign management\b|\blifecycle marketing\b|\bemail marketing\b|"
        r"\bsocial media (?:marketing|strategy|campaigns?)\b|\bbrand marketing\b|\bcontent strategy\b|\bcopywriting\b",
    ),
    "b2b_sales": (
        "sales & business development",
        r"\boutbound\b|\benterprise sales\b|\bb2b sales\b|\bpipeline management\b|\bquota\b|"
        r"\bcold calling\b|\blead generation\b|\baccount executive\b|\baccount management\b|"
        r"\bclient acquisition\b|\bpartnerships?\b|\bdeal closing\b|\bsales demos?\b|\bbusiness development\b",
    ),
    "ops_supply_chain": (
        "operations & supply chain",
        r"\boperations management\b|\bvendor management\b|\bprocess optimi[sz]ation\b|\bsupply chain\b|"
        r"\bprocurement\b|\binventory management\b|\bdispatch\b|\bfulfillment\b|\bfleet operations\b|\bprogram management\b",
    ),
    "finance_accounting": (
        "finance & accounting",
        r"\bfinancial model(?:ing|ling)\b|\bfp&a\b|\bvaluation\b|\bp&l\b|\baccounting\b|\baudit(?:ing)?\b|"
        r"\bbudgeting\b|\bforecasting\b|\bgst\b|\btaxation\b|\bstatutory\b|\binvestment banking\b|\bequity research\b",
    ),
    "recruiting_hr": (
        "recruiting & people ops",
        r"\bfull[- ]cycle recruiting\b|\btalent acquisition\b|\bsourcing candidates\b|\binterview coordination\b|"
        r"\bemployer branding\b|\bhr operations\b|\bpeople ops\b|\bonboarding employees\b|\bpayroll\b",
    ),
}
WORK_THEME_LABELS: dict[str, str] = {k: label for k, (label, _) in WORK_THEMES.items()}
_WORK_THEME_RX = {k: re.compile(rx, re.I) for k, (_, rx) in WORK_THEMES.items()}

# ---------------------------------------------------------------- resume section splitting

_SEC_EXPERIENCE = re.compile(
    r"^\s*(?:work\s+experience|professional\s+experience|experience|employment(?:\s+history)?|"
    r"career\s+history|work\s+history|internships?)\s*:?\s*$",
    re.I,
)
_SEC_PROJECTS = re.compile(
    r"^\s*(?:projects?|key\s+projects?|personal\s+projects?|academic\s+projects?|selected\s+projects?|"
    r"open\s+source)\s*:?\s*$",
    re.I,
)
_SEC_SKILLS = re.compile(
    r"^\s*(?:technical\s+skills?|skills?(?:\s*(?:&|and)\s*(?:tools?|technologies?|expertise))?|"
    r"core\s+competencies|technologies|tech\s+stack|tools?\s*(?:&|and)\s*technologies?)\s*:?\s*$",
    re.I,
)
_SEC_INLINE_SKILLS = re.compile(
    r"^\s*(?:technical\s+skills?|skills?|tech\s+stack|technologies|tools?)\s*:\s*\S+",
    re.I,
)
_SEC_EDUCATION = re.compile(
    r"^\s*(?:education|academic(?:s|\s+background)?|qualifications?|certifications?|"
    r"awards?|achievements?|publications?|languages?|interests?|hobbies?)\s*:?\s*$",
    re.I,
)
_SEC_SUMMARY = re.compile(
    r"^\s*(?:summary|professional\s+summary|profile|about(?:\s+me)?|objective)\s*:?\s*$",
    re.I,
)
# A line that clearly looks like a job/company entry when exiting an inline Skills line.
_WORK_ENTRY_HINT = re.compile(
    r"(?:19|20)\d{2}\s*(?:-|–|—|to)\s*(?:present|current|now|(?:19|20)\d{2})"
    r"|\b(?:built|developed|led|designed|architected|implemented|created|launched|engineered|managed|owned|shipped)\b",
    re.I,
)


def split_resume_sections(text: str) -> dict[str, str]:
    """Partition resume text into header, experience, projects, skills, and education.

    Handles both standalone section headings ('EXPERIENCE' on its own line) and inline
    skill lines ('Skills: React, Node, Jest...'). Anything before the first heading goes
    to 'header'.
    """
    buckets: dict[str, list[str]] = {
        "header": [],
        "experience": [],
        "projects": [],
        "skills": [],
        "education": [],
    }
    cur = "header"
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _SEC_EXPERIENCE.match(line):
            cur = "experience"
            continue
        if _SEC_PROJECTS.match(line):
            cur = "projects"
            continue
        if _SEC_SKILLS.match(line):
            cur = "skills"
            continue
        if _SEC_EDUCATION.match(line):
            cur = "education"
            continue
        if _SEC_SUMMARY.match(line):
            cur = "header"
            continue
        if _SEC_INLINE_SKILLS.match(line):
            # Single-line 'Skills: React, Node, AWS' stays in skills without swallowing the next job line.
            buckets["skills"].append(line)
            continue
        if cur == "skills" and _WORK_ENTRY_HINT.search(line) and len(line) > 45:
            cur = "experience"
        buckets[cur].append(line)

    return {k: "\n".join(v) for k, v in buckets.items()}


def _work_text(sections: dict[str, str], resume_summary: str = "") -> str:
    """Text representing what the person actually did in their career (never the skills dump)."""
    parts = [resume_summary or "", sections.get("header", ""), sections.get("experience", ""), sections.get("projects", "")]
    combined = "\n".join(p for p in parts if p).strip()
    return combined


# ---------------------------------------------------------------- frontend / backend / fullstack signals

# Careful: "integrated with backend APIs" or "collaborated with backend team" is FRONTEND work, not backend!
_CONSUME_API = re.compile(
    r"\b(?:consum(?:ed|ing)|integrat(?:ed|ing)\s+with|collaborat(?:ed|ing)\s+with|"
    r"partner(?:ed|ing)\s+with|work(?:ed|ing)\s+with|coordina\w+\s+with)\s+(?:the\s+)?"
    r"(?:backend|back[- ]?end|server|api|rest\s+api|graphql\s+api)",
    re.I,
)
_CONSUME_UI = re.compile(
    r"\b(?:collaborat(?:ed|ing)\s+with|partner(?:ed|ing)\s+with|work(?:ed|ing)\s+with|supporting)\s+(?:the\s+)?"
    r"(?:frontend|front[- ]?end|ui|design)\s+(?:team|engineers?|developers?)",
    re.I,
)

_FE_TITLE_RX = re.compile(
    r"\bfront[\s-]?end\b|\bui\s+(?:engineer|developer|architect)\b|\breact(?:\.?js)?\s+(?:engineer|developer)\b|"
    r"\bangular\s+(?:engineer|developer)\b|\bvue(?:\.?js)?\s+(?:engineer|developer)\b|\bnext\.?js\s+(?:engineer|developer)\b|"
    r"\bsvelte\s+(?:engineer|developer)\b|\bweb\s+ui\b",
    re.I,
)
_BE_TITLE_RX = re.compile(
    r"\bback[\s-]?end\b|\bnode(?:\.?js)?\s+(?:engineer|developer)\b|\bgolang\s+(?:engineer|developer)\b|"
    r"\bgo\s+(?:backend|engineer|developer)\b|\bjava\s+(?:backend|engineer|developer)\b|"
    r"\bpython\s+backend\b|\bdjango\s+(?:engineer|developer)\b|\bspring\s?boot\s+(?:engineer|developer)\b|"
    r"\bfastapi\s+(?:engineer|developer)\b|\brails\s+(?:engineer|developer)\b|\bphp\s+(?:engineer|developer)\b|"
    r"\blaravel\s+(?:engineer|developer)\b|\bapi\s+(?:engineer|developer)\b|\bserver[- ]?side\b|"
    r"\bdistributed\s+systems?\s+(?:engineer|developer)\b|\bplatform\s+backend\b",
    re.I,
)
_FS_TITLE_RX = re.compile(
    r"\bfull[\s-]?stack\b|\bmern\b|\bmean\b|\bfounding\s+(?:software\s+)?engineer\b|\bproduct\s+engineer\b",
    re.I,
)

_FE_WORK_RX = re.compile(
    r"\bfront[\s-]?end\b|\breact(?:\.?js)?\b|\bnext\.?js\b|\bangular\b|\bvue(?:\.?js)?\b|\bsvelte\b|"
    r"\bredux\b|\bzustand\b|\btailwind\b|\bcss\b|\bsass\b|\bscss\b|\bwebpack\b|\bvite\b|"
    r"\bdesign\s+systems?\b|\bcomponent\s+librar|\bui\s+components?\b|\bresponsive\s+(?:ui|web|layout)|"
    r"\bcore\s+web\s+vitals?\b|\baccessibility\b|\ba11y\b|\bstorybook\b|\bbrowser\b|\bdom\b|\bspa\b|\bssr\b",
    re.I,
)
_BE_WORK_RX = re.compile(
    r"\bback[\s-]?end\b|\bmicroservices?\b|\bdistributed\s+systems?\b|\brest(?:ful)?\s+apis?\b|\bgraphql\s+apis?\b|\bgrpc\b|"
    r"\bserver[- ]?side\b|\bnode(?:\.?js)?\s+(?:backend|api|server|services?|microservices?)\b|"
    r"\bexpress(?:\.?js)?\b|\bnest\.?js\b|\bdjango\b|\bfastapi\b|\bflask\b|\bspring\s?boot\b|\bgolang\b|"
    r"\bkafka\b|\brabbitmq\b|\bsqs\b|\bmessage\s+queues?\b|\bworker\s+queues?\b|\bbackground\s+workers?\b|"
    r"\bschema\s+design\b|\bquery\s+optimi[sz]ation\b|\bdatabase\s+(?:design|migrations?|indexing|sharding)\b|"
    r"\bpostgres(?:ql)?\b|\bmysql\b|\bmongodb\b|\bredis\b|\bdynamodb\b|\belasticsearch\b|\brate\s+limit",
    re.I,
)

_FE_SKILL_SET = {"react", "react.js", "reactjs", "next.js", "nextjs", "angular", "vue", "vue.js", "svelte", "redux", "tailwind", "html", "css", "sass", "webpack", "storybook"}
_BE_SKILL_SET = {"node", "node.js", "nodejs", "express", "nestjs", "django", "flask", "fastapi", "spring boot", "spring", "golang", "go", "java", "postgresql", "postgres", "mysql", "mongodb", "redis", "kafka", "rabbitmq", "grpc", "microservices", "ruby on rails", "laravel", "php", "c#", ".net"}


def _clean_for_discipline(text: str) -> str:
    """Neutralize phrases where a frontend dev mentions collaborating with backend (and vice versa)."""
    t = _CONSUME_API.sub(" ", text or "")
    t = _CONSUME_UI.sub(" ", t)
    return kinds._clean(t)


def _classify_web_discipline(lead: str, work: str) -> tuple[str, list[str]]:
    """Determine whether a web/software person is frontend, backend, or fullstack from work history.

    Returns (primary_discipline_or_empty, list_of_disciplines).
    """
    lead_c = _clean_for_discipline(lead)
    work_c = _clean_for_discipline(work)

    fe_title = len(_FE_TITLE_RX.findall(lead_c)) * 4 + len(_FE_TITLE_RX.findall(work_c)) * 3
    be_title = len(_BE_TITLE_RX.findall(lead_c)) * 4 + len(_BE_TITLE_RX.findall(work_c)) * 3
    fs_title = len(_FS_TITLE_RX.findall(lead_c)) * 5 + len(_FS_TITLE_RX.findall(work_c)) * 3

    fe_work = len(_FE_WORK_RX.findall(work_c))
    be_work = len(_BE_WORK_RX.findall(work_c))

    fe_score = fe_title + fe_work
    be_score = be_title + be_work

    if fs_title >= 3:
        return "fullstack", ["fullstack"]

    # Clearly both substantial frontend AND substantial backend work in experience/projects -> fullstack
    if fe_score >= 4 and be_score >= 4 and min(fe_score, be_score) >= 0.45 * max(fe_score, be_score):
        return "fullstack", ["fullstack"]

    if fe_score > 0 and fe_score >= be_score * 2 and be_title == 0:
        return "frontend", ["frontend"]
    if be_score > 0 and be_score >= fe_score * 2 and fe_title == 0:
        return "backend", ["backend"]

    if fe_title > be_title and fe_score >= 3:
        return "frontend", ["frontend"]
    if be_title > fe_title and be_score >= 3:
        return "backend", ["backend"]

    if fe_score >= 3 and be_score == 0:
        return "frontend", ["frontend"]
    if be_score >= 3 and fe_score == 0:
        return "backend", ["backend"]
    if fe_score >= 2 and be_score >= 2:
        return "fullstack", ["fullstack"]
    if fe_score >= 2:
        return "frontend", ["frontend"]
    if be_score >= 2:
        return "backend", ["backend"]
    return "", []


# ---------------------------------------------------------------- role inference from resume

_RESUME_ROLE_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("software", re.compile(
        r"\b(?:software\s+(?:engineer|developer)|sde\b|front[\s-]?end|back[\s-]?end|full[\s-]?stack|"
        r"web\s+developer|mobile\s+(?:engineer|developer)|android\s+developer|ios\s+developer|"
        r"devops|site\s+reliability|\bsre\b|platform\s+engineer|systems?\s+engineer|qa\s+engineer|\bsdet\b|"
        r"embedded\s+(?:software|engineer)|firmware|microservices?|apis?)\b", re.I)),
    ("data", re.compile(
        r"\b(?:data\s+(?:scientist|analyst|engineer|analytics)|machine\s+learning|deep\s+learning|"
        r"ml\s+engineer|ai\s+engineer|business\s+analyst|product\s+analyst|analytics\s+engineer|"
        r"business\s+intelligence|\bbi\s+analyst|tableau|power\s+bi|etl\s+pipeline|a/b\s+test|"
        r"sql.{0,30}(?:python|excel)|(?:python|excel).{0,30}sql)\b", re.I)),
    ("product", re.compile(
        r"\b(?:product\s+manager|associate\s+product\s+manager|\bapm\b|product\s+management|"
        r"product\s+owner|product\s+roadmap|\bprd\b)\b", re.I)),
    ("design", re.compile(
        r"\b(?:product\s+designer|ui/ux\s+designer|ux\s+designer|ui\s+designer|ux\s+researcher|"
        r"graphic\s+designer|visual\s+designer|interaction\s+design|wirefram|figma)\b", re.I)),
    ("marketing", re.compile(
        r"\b(?:digital\s+marketing|marketing\s+(?:manager|specialist|intern|associate|lead)|"
        r"performance\s+marketing|brand\s+marketing|social\s+media\s+marketing|\bseo\b|\bsem\b|google\s+ads|meta\s+ads)\b", re.I)),
    ("growth", re.compile(r"\b(?:growth\s+(?:manager|marketer|hacker|analyst|lead|associate)|user\s+acquisition)\b", re.I)),
    ("sales", re.compile(
        r"\b(?:business\s+development|account\s+executive|sales\s+(?:manager|executive|lead|representative|associate)|"
        r"\bbde\b|\bbdr\b|\bsdr\b|enterprise\s+sales|cold\s+calling|quota)\b", re.I)),
    ("operations", re.compile(
        r"\b(?:operations\s+(?:manager|analyst|associate|lead|executive)|supply\s+chain|logistics\s+operations|procurement|vendor\s+management)\b", re.I)),
    ("finance", re.compile(
        r"\b(?:financial\s+analyst|investment\s+banking|chartered\s+accountant|\bfp&a\b|financial\s+model|"
        r"equity\s+research|corporate\s+finance|accounting|auditor|taxation)\b", re.I)),
    ("consulting", re.compile(r"\b(?:management\s+consultant|strategy\s+consultant|business\s+consultant|consulting\s+(?:intern|analyst|associate))\b", re.I)),
    ("hr", re.compile(r"\b(?:human\s+resources|talent\s+acquisition|technical\s+recruiter|recruiter|people\s+ops|hr\s+(?:intern|generalist|manager|operations))\b", re.I)),
    ("content", re.compile(r"\b(?:content\s+(?:writer|strategist|marketing|manager)|copywriter|technical\s+writer|editor)\b", re.I)),
    ("business", re.compile(r"\b(?:business\s+analyst|strategy\s+(?:analyst|associate|manager)|chief\s+of\s+staff|founder'?s?\s+office)\b", re.I)),
]


def _infer_roles(work: str, full_text: str) -> list[str]:
    scored: list[tuple[int, str]] = []
    for role, rx in _RESUME_ROLE_PATTERNS:
        hits = len(rx.findall(work)) * 2 + len(rx.findall(full_text))
        if hits >= 2:
            scored.append((hits, role))
    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored[:3]]


# ---------------------------------------------------------------- skill extraction (core vs secondary)

_KNOWN_SKILLS: list[tuple[str, re.Pattern]] = []


def _skill_patterns() -> list[tuple[str, re.Pattern]]:
    if not _KNOWN_SKILLS:
        extra = [
            "redis", "kafka", "graphql", "grpc", "svelte", "vue", "angular", "redux", "tailwind",
            "fastapi", "nestjs", "rails", "ruby", "php", "laravel", "rust", "c#", ".net",
            "terraform", "gcp", "azure", "airflow", "dbt", "snowflake", "bigquery", "elasticsearch",
            "playwright", "cypress", "jest", "pytest", "prometheus", "grafana", "datadog",
            "openai", "langchain", "rag", "solidity", "unity", "c++", "node", "postgres",
        ]
        seen = set()
        for raw in list(skill_catalog.COMMON) + extra:
            s = raw.strip().lower()
            if not s or s in seen:
                continue
            seen.add(s)
            pat = rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])"
            _KNOWN_SKILLS.append((s, re.compile(pat, re.I)))
    return _KNOWN_SKILLS


_SKILL_ALIASES = {
    "node": "node.js",
    "nodejs": "node.js",
    "reactjs": "react",
    "react.js": "react",
    "nextjs": "next.js",
    "vuejs": "vue",
    "vue.js": "vue",
    "postgres": "postgresql",
    "golang": "go",
    "ts": "typescript",
    "js": "javascript",
    "k8s": "kubernetes",
    "ml": "machine learning",
    "genai": "generative ai",
}


def canonical_skill(s: str) -> str:
    clean = (s or "").strip().lower()
    return _SKILL_ALIASES.get(clean, clean)


def _extract_skills_in(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for name, rx in _skill_patterns():
        if rx.search(text):
            c = canonical_skill(name)
            if c not in seen:
                seen.add(c)
                found.append(c)
    return found


# ---------------------------------------------------------------- meaningful work keywords

_STOP = {
    "about", "across", "after", "again", "against", "along", "already", "also", "always", "among",
    "and", "another", "apply", "applying", "areas", "around", "based", "being", "below", "between",
    "both", "bring", "build", "building", "built", "candidate", "candidates", "career", "college",
    "company", "company's", "create", "created", "creating", "current", "currently", "daily",
    "degree", "deliver", "delivered", "design", "designed", "develop", "developed", "developer",
    "developing", "development", "different", "direct", "driven", "during", "email", "end",
    "engineer", "engineering", "engineers", "ensure", "environment", "every", "excellent",
    "experience", "experienced", "fast", "feature", "features", "first", "focus", "focused",
    "following", "found", "fresher", "from", "full", "good", "great", "growing", "hands", "have",
    "having", "help", "helping", "high", "hire", "hiring", "ideal", "impact", "implement",
    "implemented", "improve", "improved", "improving", "include", "including", "india", "indian",
    "industry", "intern", "internship", "into", "join", "joining", "junior", "keep", "knowledge",
    "large", "lead", "leading", "learn", "learning", "level", "like", "linked", "linkedin", "local",
    "location", "looking", "mail", "maintain", "make", "making", "manage", "managed", "management",
    "manager", "many", "members", "minimum", "months", "more", "most", "multiple", "must", "need",
    "needed", "needs", "next", "nice", "only", "open", "opening", "openings", "opportunity",
    "other", "others", "over", "own", "owned", "ownership", "part", "passionate", "people",
    "person", "place", "please", "plus", "position", "post", "present", "problem", "problems",
    "process", "product", "products", "profile", "project", "projects", "proven", "quality",
    "quick", "quickly", "real", "recent", "related", "relevant", "remote", "required",
    "requirements", "responsibilities", "resume", "right", "role", "roles", "same", "scale",
    "school", "seeking", "send", "senior", "service", "services", "share", "ship", "shipped",
    "should", "similar", "since", "skill", "skills", "small", "software", "solid", "solutions",
    "some", "someone", "solving", "stack", "start", "startup", "strong", "student", "students",
    "support", "system", "systems", "take", "team", "teams", "tech", "technical", "technologies",
    "technology", "that", "their", "them", "then", "there", "these", "they", "things", "this",
    "those", "through", "time", "title", "today", "together", "tool", "tools", "under",
    "understanding", "university", "urgent", "used", "user", "users", "using", "various", "very",
    "want", "well", "what", "when", "where", "which", "while", "will", "with", "within", "without",
    "work", "worked", "working", "works", "world", "would", "write", "writing", "year", "years",
    "your",
}
_TOKEN_RX = re.compile(r"[a-z][a-z0-9+#.-]{2,24}")


def extract_work_keywords(text: str, limit: int = 30) -> list[str]:
    """Meaningful domain/work nouns from career experience or job descriptions (excluding generic filler)."""
    if not text:
        return []
    counts: dict[str, int] = {}
    for tok in _TOKEN_RX.findall(text.lower()):
        t = tok.strip(".-")
        if len(t) < 4 or t in _STOP or t.isdigit():
            continue
        counts[t] = counts.get(t, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [w for w, _ in ranked[:limit]]


# ---------------------------------------------------------------- public analyzers

def extract_domains(text: str, limit: int = 4) -> list[str]:
    if not text:
        return []
    hits: list[tuple[int, str]] = []
    for k, rx in _DOMAIN_RX.items():
        n = len(rx.findall(text))
        if n:
            hits.append((n, k))
    hits.sort(key=lambda x: -x[0])
    return [k for _, k in hits[:limit]]


def extract_work_themes(text: str, limit: int = 6) -> list[str]:
    if not text:
        return []
    cleaned = _clean_for_discipline(text)
    hits: list[tuple[int, str]] = []
    for k, rx in _WORK_THEME_RX.items():
        n = len(rx.findall(cleaned))
        if n:
            hits.append((n, k))
    hits.sort(key=lambda x: -x[0])
    return [k for _, k in hits[:limit]]


# ---------------------------------------------------------------- proof points (project-level CV evidence)

_PROOF_ACTION = re.compile(
    r"\b(built|shipped|architected|designed|created|launched|developed|scaled|reduced|increased|"
    r"led|automated|deployed|engineered|implemented|migrated|optimi[sz]ed|cut|improved|owned|wrote)\b",
    re.I,
)
_PROOF_METRIC = re.compile(
    r"\d+(?:\.\d+)?\s*(?:%|x\b|k\b|m\b|ms\b|s\b|users?|requests?|req/s|rps|qps|days?|hours?|mins?|"
    r"lakh|crore|cr\b|customers?|clients?|downloads?|posts?|jobs?|records?|rows?|\$|₹)",
    re.I,
)
_PROOF_SKIP = (
    "@", "http://", "https://", "linkedin.com", "github.com", "cgpa", "gpa",
    "b.tech", "b.e.", "m.tech", "university", "college", "high school", "education",
)
_WORD_STOP = {
    "with", "from", "that", "this", "have", "been", "were", "will", "your", "their", "about",
    "into", "using", "used", "work", "working", "team", "role", "company", "hiring", "looking",
    "build", "built", "develop", "developed", "engineer", "engineering", "software", "experience",
    "years", "strong", "skills", "good", "great", "plus", "more", "than", "over", "under", "across",
}


def extract_proof_points(resume_text: str, limit: int = 6) -> list[dict[str, Any]]:
    """Deterministically pull concrete built/shipped proof points from experience & projects.

    Replaces a vector DB (like Qdrant) for 1-2 page resumes: runs in microseconds with zero RAM
    overhead and works both offline and as a fallback before AI parsing finishes.
    """
    raw = (resume_text or "").strip()
    if not raw:
        return []
    sections = split_resume_sections(raw)
    source = "\n".join(p for p in (sections.get("experience", ""), sections.get("projects", "")) if p).strip()
    if not source:
        source = raw

    scored: list[tuple[int, int, dict[str, Any]]] = []
    seen_keys: set[str] = set()
    idx = 0
    for chunk in re.split(r"[\n•●▪]+", source):
        line = re.sub(r"^[\s\-*>0-9.)]+", "", chunk).strip()
        if not (25 <= len(line) <= 240):
            continue
        low = line.lower()
        if any(skip in low for skip in _PROOF_SKIP):
            continue
        if re.match(r"^(?:skills?|technologies|languages|frameworks|tools|interests|hobbies)\s*:", low):
            continue
        has_action = bool(_PROOF_ACTION.search(line))
        has_metric = bool(_PROOF_METRIC.search(line))
        if not (has_action or has_metric):
            continue
        line_skills = _extract_skills_in(line)[:6]
        score = (3 if has_action else 0) + (3 if has_metric else 0) + min(len(line_skills), 3)
        if score < 3:
            continue
        key = re.sub(r"[^a-z0-9]+", "", low)[:48]
        if not key or key in seen_keys:
            continue
        seen_keys.add(key)
        scored.append((score, -idx, {
            "title": "",
            "summary": line[:220],
            "skills": line_skills,
            "has_metric": has_metric,
        }))
        idx += 1

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [item for _, _, item in scored[:limit]]


def _meaningful_words(text: str) -> set[str]:
    return {
        w for w in re.findall(r"[a-z][a-z0-9+#.-]{2,}", (text or "").lower())
        if w not in _WORD_STOP and len(w) >= 3
    }


def select_proof_points(
    proof_points: list[dict[str, Any]] | None,
    resume_text: str,
    job: dict[str, Any],
    company_brief: dict[str, Any] | None = None,
    limit: int = 2,
) -> list[dict[str, Any]]:
    """Pick the 1-2 resume projects/achievements most relevant to this specific job & company."""
    cands = [p for p in (proof_points or []) if isinstance(p, dict) and (p.get("summary") or "").strip()]
    if not cands and resume_text:
        cands = extract_proof_points(resume_text, limit=6)
    if not cands:
        return []

    brief = company_brief or job.get("company_brief") or {}
    wp = job.get("work_profile") or {}
    target_skills: set[str] = set()
    for raw_sk in list(job.get("skills") or []) + list(wp.get("core_skills") or []) + list(brief.get("tech_stack") or []):
        c = canonical_skill(str(raw_sk))
        if c:
            target_skills.add(c)
    job_blob = "\n".join(str(x) for x in (
        job.get("title") or "",
        job.get("company") or "",
        job.get("summary") or "",
        (job.get("raw_text") or "")[:2000],
        brief.get("product") or "",
        " ".join(wp.get("work_keywords") or []),
    ) if x)
    for sk in _extract_skills_in(job_blob):
        target_skills.add(sk)
    target_words = _meaningful_words(job_blob)

    ranked: list[tuple[int, int, dict[str, Any]]] = []
    for i, item in enumerate(cands):
        summary = (item.get("summary") or "").strip()
        title = (item.get("title") or "").strip()
        item_skills = {canonical_skill(str(s)) for s in (item.get("skills") or []) if canonical_skill(str(s))}
        if not item_skills:
            item_skills = set(_extract_skills_in(f"{title} {summary}"))
        item_words = _meaningful_words(f"{title} {summary}")

        skill_hits = len(item_skills & target_skills)
        word_hits = len(item_words & target_words)
        has_metric = bool(item.get("has_metric") or _PROOF_METRIC.search(summary))
        score = skill_hits * 5 + min(word_hits, 6) * 2 + (2 if has_metric else 0)
        ranked.append((score, -i, item))

    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [item for _, _, item in ranked[:limit]]


def analyze_resume(resume_text: str, resume_summary: str = "") -> dict[str, Any]:
    """Deterministically build a holistic career profile from resume text.

    Strict rule: tracks, work_themes, domains, and core_skills come from actual career work
    (header/summary + experience + projects), NEVER from the skills keyword dump.
    """
    text = (resume_text or "").strip()
    if not text:
        return {}
    sections = split_resume_sections(text)
    work = _work_text(sections, resume_summary)
    lead = (resume_summary or sections.get("header") or text[:300]).strip()
    skills_section = sections.get("skills", "")

    # 1. Engineering/tech tracks: web discipline (frontend vs backend vs fullstack) + specialist tracks
    primary_web, web_tracks = _classify_web_discipline(lead, work)
    other_tracks = kinds.infer_tracks(work, lead, include_web=False)
    tracks: list[str] = []
    for t in web_tracks + other_tracks:
        if t not in tracks:
            tracks.append(t)

    primary_track = primary_web or (tracks[0] if tracks else "")

    # 3. Domains & work themes from actual work (never the skills dump)
    domains = extract_domains(work)
    work_themes = extract_work_themes(work)

    # 2b. Roles from actual work (only add 'data' if the resume actually shows data/ML work,
    # not merely because a full-stack engineer mentions building an LLM/AI feature).
    roles = _infer_roles(work, text)
    if tracks and "software" not in roles:
        if any(t in ("frontend", "backend", "fullstack", "mobile", "devops", "qa", "security", "erp", "hardware") for t in tracks):
            roles = ["software"] + [r for r in roles if r != "software"]
    has_data_work = bool(set(work_themes) & {"ml_modeling", "data_pipelines", "bi_analytics"})
    if "ai" in tracks and has_data_work and "data" not in roles:
        roles.append("data")
    roles = [r for r in roles if r in ROLE_CATEGORIES][:3]

    # 4. Tiered skills: core (proven in experience/projects/header) vs secondary (only in skills section)
    has_exp = bool(sections.get("experience") or sections.get("projects"))
    core_source = "\n".join(p for p in (sections.get("experience", ""), sections.get("projects", ""), sections.get("header", ""), resume_summary or "") if p)
    core_skills = _extract_skills_in(core_source if has_exp else work)[:15]
    core_set = set(core_skills)
    secondary_skills = [s for s in _extract_skills_in(skills_section) if s not in core_set][:15]

    # 5. Work keywords from experience/projects (excluding skills dump)
    work_keywords = extract_work_keywords(work, limit=25)

    # 6. Concrete project/achievement proof points for targeted cold emails
    proof_points = extract_proof_points(text, limit=6)

    return {
        "primary_track": primary_track,
        "tracks": tracks[:4],
        "roles": roles,
        "domains": domains,
        "work_themes": work_themes,
        "core_skills": core_skills,
        "secondary_skills": secondary_skills,
        "work_keywords": work_keywords,
        "proof_points": proof_points,
        "source": "heuristic",
    }


def merge_ai_resume(resume_text: str, ai_parsed, resume_summary: str = "") -> dict[str, Any]:
    """Merge AI-extracted ResumeProfile with deterministic resume analysis.

    AI understands nuance, job progression and implicit domains; deterministic rules fill
    in work_keywords and guard against missing fields.
    """
    base = analyze_resume(resume_text, resume_summary or getattr(ai_parsed, "summary", ""))
    if ai_parsed is None:
        return base

    valid_tracks = set(kinds.TRACKS)
    ai_tracks = [t for t in (getattr(ai_parsed, "tracks", None) or []) if t in valid_tracks]
    ai_primary = getattr(ai_parsed, "primary_track", "") or ""
    if ai_primary not in valid_tracks:
        ai_primary = ai_tracks[0] if ai_tracks else ""
    if ai_primary and ai_primary not in ai_tracks:
        ai_tracks = [ai_primary] + ai_tracks

    ai_domains = [d for d in (getattr(ai_parsed, "domains", None) or []) if d in DOMAINS]
    ai_themes = [w for w in (getattr(ai_parsed, "work_themes", None) or []) if w in WORK_THEMES]
    ai_roles = [r for r in (getattr(ai_parsed, "suggested_roles", None) or []) if r in ROLE_CATEGORIES]

    ai_core = []
    seen_c: set[str] = set()
    for s in (getattr(ai_parsed, "core_skills", None) or []):
        c = canonical_skill(s)
        if c and c not in seen_c:
            seen_c.add(c)
            ai_core.append(c)

    ai_sec = []
    seen_s = set(seen_c)
    for s in (getattr(ai_parsed, "secondary_skills", None) or []):
        c = canonical_skill(s)
        if c and c not in seen_s:
            seen_s.add(c)
            ai_sec.append(c)

    # If AI didn't split core/secondary (older schema or partial output), fall back to heuristic split.
    core_skills = ai_core[:15] if ai_core else base.get("core_skills", [])
    core_set = set(core_skills)
    if ai_sec:
        secondary_skills = [s for s in ai_sec if s not in core_set][:15]
    else:
        all_ai = [canonical_skill(s) for s in (getattr(ai_parsed, "skills", None) or []) if canonical_skill(s)]
        secondary_skills = [s for s in (base.get("secondary_skills", []) + all_ai) if s not in core_set][:15]

    # Union domains & work themes (AI first, then deterministic additions)
    domains = list(dict.fromkeys(ai_domains + base.get("domains", [])))[:5]
    work_themes = list(dict.fromkeys(ai_themes + base.get("work_themes", [])))[:8]

    # Merge structured AI proof points first, then fill up to 6 with deterministic bullets.
    merged_proofs: list[dict[str, Any]] = []
    seen_p: set[str] = set()
    for raw_p in (getattr(ai_parsed, "proof_points", None) or []):
        p_dict = raw_p.model_dump() if hasattr(raw_p, "model_dump") else (raw_p if isinstance(raw_p, dict) else {})
        summ = (p_dict.get("summary") or "").strip()[:220]
        if not summ:
            continue
        key = re.sub(r"[^a-z0-9]+", "", summ.lower())[:48]
        if key in seen_p:
            continue
        seen_p.add(key)
        p_skills = [canonical_skill(str(x)) for x in (p_dict.get("skills") or []) if canonical_skill(str(x))][:6]
        merged_proofs.append({
            "title": (p_dict.get("title") or "").strip()[:80],
            "summary": summ,
            "skills": p_skills or _extract_skills_in(summ)[:6],
            "has_metric": bool(_PROOF_METRIC.search(summ)),
        })
    for base_p in (base.get("proof_points") or []):
        if len(merged_proofs) >= 6:
            break
        summ = (base_p.get("summary") or "").strip()
        key = re.sub(r"[^a-z0-9]+", "", summ.lower())[:48]
        if key and key not in seen_p:
            seen_p.add(key)
            merged_proofs.append(base_p)

    return {
        "primary_track": ai_primary or base.get("primary_track", ""),
        "tracks": (ai_tracks or base.get("tracks", []))[:4],
        "roles": (ai_roles or base.get("roles", []))[:3],
        "domains": domains,
        "work_themes": work_themes,
        "core_skills": core_skills,
        "secondary_skills": secondary_skills,
        "work_keywords": base.get("work_keywords", []),
        "proof_points": merged_proofs[:6],
        "source": "ai",
    }


def analyze_job_text(
    title: str,
    summary: str = "",
    raw_text: str = "",
    company: str = "",
    skills: list[str] | None = None,
    role_category: str = "",
) -> dict[str, Any]:
    """Deterministically build a job's work_profile from title, company, summary, description & skills."""
    title_t = title or ""
    body = "\n".join(p for p in (title_t, company or "", summary or "", (raw_text or "")[:3500]) if p)
    skill_list = [canonical_skill(s) for s in (skills or []) if canonical_skill(s)]

    # 1. Tracks: start with title, then refine generic SWE titles using description/summary & skills.
    jt = kinds.job_tracks(title_t)
    # If title didn't specify frontend/backend/fullstack (e.g. "Software Engineer"), read the description!
    web_set = {"frontend", "backend", "fullstack"}
    if not (jt & web_set) and not (jt & kinds.EXCLUSIVE) and role_category in ("software", "data", ""):
        desc = "\n".join(p for p in (summary or "", (raw_text or "")[:2500]) if p)
        if desc.strip():
            web_primary, web_list = _classify_web_discipline(title_t, desc)
            if web_list:
                jt |= set(web_list)
            elif skill_list:
                # Only if skills overwhelmingly point to one side (e.g., ["react", "typescript", "css"] with 0 backend)
                fe_n = sum(1 for s in skill_list if s in _FE_SKILL_SET)
                be_n = sum(1 for s in skill_list if s in _BE_SKILL_SET)
                if fe_n >= 2 and be_n == 0:
                    jt.add("frontend")
                elif be_n >= 2 and fe_n == 0:
                    jt.add("backend")
                elif fe_n >= 2 and be_n >= 2:
                    jt.add("fullstack")
        # Also detect AI/mobile/devops from summary if title was generic "Software Engineer"
        if not jt and desc.strip():
            for t in ("ai", "mobile", "devops"):
                if len(kinds._RX[t].findall(kinds._clean(desc))) >= 2:
                    jt.add(t)

    # 2. Domains & work themes
    domains = extract_domains(body, limit=3)
    work_themes = extract_work_themes(body, limit=6)

    # 3. Core skills (combine extracted job skills + canonical skills in title/summary)
    found_skills = list(dict.fromkeys(skill_list + _extract_skills_in(f"{title_t}\n{summary or ''}")))[:10]

    # 4. Work keywords from title + summary + opening of raw_text
    kw_source = "\n".join(p for p in (title_t, summary or "", (raw_text or "")[:1500]) if p)
    work_keywords = extract_work_keywords(kw_source, limit=20)

    return {
        "tracks": sorted(jt),
        "domains": domains,
        "work_themes": work_themes,
        "core_skills": found_skills,
        "work_keywords": work_keywords,
    }


def merge_ai_job(
    ai_fields_obj,
    title: str,
    summary: str = "",
    raw_text: str = "",
    company: str = "",
    skills: list[str] | None = None,
    role_category: str = "",
) -> dict[str, Any]:
    """Merge AI-extracted job work fields with deterministic job analysis."""
    base = analyze_job_text(title, summary, raw_text, company, skills, role_category)
    if ai_fields_obj is None:
        return base
    valid_tracks = set(kinds.TRACKS)
    ai_tracks = [t for t in (getattr(ai_fields_obj, "tracks", None) or []) if t in valid_tracks]
    ai_domains = [d for d in (getattr(ai_fields_obj, "domains", None) or []) if d in DOMAINS]
    ai_themes = [w for w in (getattr(ai_fields_obj, "work_themes", None) or []) if w in WORK_THEMES]

    # Preserve title-derived exclusive tracks (QA, SAP, hardware...) so AI can't accidentally drop a safety blocker.
    title_exclusive = kinds.job_tracks(title) & kinds.EXCLUSIVE
    tracks = sorted(set(ai_tracks or base["tracks"]) | title_exclusive)
    domains = list(dict.fromkeys(ai_domains + base["domains"]))[:4]
    work_themes = list(dict.fromkeys(ai_themes + base["work_themes"]))[:6]

    return {
        "tracks": tracks,
        "domains": domains,
        "work_themes": work_themes,
        "core_skills": base["core_skills"],
        "work_keywords": base["work_keywords"],
    }


def profile_for(p) -> dict[str, Any]:
    """Return a Profile's holistic career_profile, computing it from resume_text if absent."""
    cp = getattr(p, "career_profile", None) or {}
    if cp and (cp.get("tracks") or cp.get("roles") or cp.get("work_themes") or cp.get("domains") or cp.get("core_skills") or cp.get("source")):
        return cp
    resume = getattr(p, "resume_text", "") or ""
    if not resume.strip():
        return {}
    computed = analyze_resume(resume, getattr(p, "resume_summary", "") or "")
    try:
        p.career_profile = computed
    except Exception:
        pass
    return computed


def job_profile_for(job) -> dict[str, Any]:
    """Return a Job's work_profile, computing it cheaply without triggering deferred raw_text loads."""
    wp = getattr(job, "work_profile", None) or {}
    if wp and ("tracks" in wp or "work_themes" in wp or "domains" in wp):
        return wp
    # Avoid triggering a lazy SQL load on deferred Job.raw_text!
    raw_text = ""
    raw_dict = getattr(job, "__dict__", {})
    if "raw_text" in raw_dict and raw_dict["raw_text"]:
        raw_text = raw_dict["raw_text"]
    return analyze_job_text(
        title=getattr(job, "title", "") or "",
        summary=getattr(job, "summary", "") or "",
        raw_text=raw_text,
        company=getattr(job, "company", "") or "",
        skills=getattr(job, "skills", None) or [],
        role_category=getattr(job, "role_category", "") or "",
    )

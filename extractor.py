"""
AI & Heuristic Extractor for HiringSonar.
Converts unstructured LinkedIn feed posts into structured job records with tags,
application channels, and auto-generated Cold DM outreach pitches.
Strictly extracts the exact role and authentic company name from post headlines,
rejecting placeholder strings like 'Growing Tech Startup'.
"""

import re
import json
import os
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List

# Negative signals: Posts where people are looking for work, not hiring
SEEKER_PATTERNS = [
    r"#opentowork",
    r"open\s+to\s+work",
    r"looking\s+for\s+(a\s+)?(new\s+)?(role|job|opportunity|position|internship)",
    r"i\s+am\s+(actively\s+)?looking\s+for",
    r"i\s+was\s+(recently\s+)?laid\s+off",
    r"seeking\s+new\s+opportunities",
    r"hire\s+me",
    r"my\s+resume\s+is\s+attached",
    r"open\s+for\s+roles"
]

# Rant, commentary, opinion, and engagement-farming detection
RANT_AND_DISCUSSION_PATTERNS = [
    r"engagement\s+farming",
    r"toxic\s+trend",
    r"end\s+the\s+[\"\'\‘\“]?dm\s+me",
    r"ka\s+naya\s+trend",
    r"recruiters\s+must",
    r"dear\s+recruiters",
    r"request\s+to\s+recruiters",
    r"recruiters\s+need\s+to",
    r"hiring\s+ke\s+naam\s+par",
    r"why\s+do\s+recruiters",
    r"candidates\s+(are\s+)?(already\s+)?navigating",
    r"use\s+up\s+their\s+scarce",
    r"unpopular\s+opinion",
    r"do\s+you\s+agree",
    r"agree\s*\?",
    r"what\s+are\s+your\s+thoughts",
    r"#employerbranding",
    r"#talentacquisition",
    r"#recruitmenttrends",
    r"story\s+time",
    r"my\s+friend\s+is\s+hiring",
    r"hot\s+take",
    r"rant\s*:",
    r"let['’]s\s+talk\s+about\s+the\s+most\s+toxic",
    r"a\s+recruiter\s+posts\s+a\s+vague",
    r"in\s+my\s+opinion",
    r"thoughts\s+on\s+this"
]

# Tech skills / tags catalog
TECH_TAGS = [
    "Python", "JavaScript", "TypeScript", "React", "Next.js", "Vue", "Angular",
    "Node.js", "Golang", "Rust", "Java", "Kotlin", "Swift", "Flutter",
    "PostgreSQL", "MongoDB", "MySQL", "Redis", "AWS", "GCP", "Azure",
    "Docker", "Kubernetes", "DevOps", "AI", "ML", "LLM", "Full Stack",
    "Frontend", "Backend", "Mobile", "UI/UX", "Product Designer", "Data Engineer",
    "Product Manager", "Solidity", "Web3", "Founding", "Intern", "Junior", "Senior", "iOS", "Android",
    "QA", "Automation", "UiPath", ".NET", "C#", "Spring Boot"
]

VALID_ROLE_KEYWORDS = [
    "engineer", "developer", "designer", "architect", "devops", "founding",
    "tech lead", "data scientist", "ai", "ml", "ios", "android", "fullstack",
    "full stack", "frontend", "backend", "software", "qa", "agentic", "product",
    "sde", "mts", "cloud", "platform", "security", "intern", "tester", "support",
    "sysadmin", "infrastructure", "analyst", "lead"
]

INVALID_GENERIC_TITLES = [
    "software engineer / tech role",
    "strong engineer",
    "motivated full stack web engineer",
    "smart founding engineer",
    "for a java full stack developer",
    "n ai engineer / ai agent engineer"
]

def is_rant_or_discussion(text: str) -> bool:
    """Detect if post is an opinion rant, discussion, or complaint about hiring."""
    text_lower = text.lower()
    for pattern in RANT_AND_DISCUSSION_PATTERNS:
        if re.search(pattern, text_lower):
            return True
    return False

def is_hiring_post(text: str) -> bool:
    """Check if post is an actual hiring opportunity and not a seeker or discussion post."""
    text_lower = text.lower()
    
    if is_rant_or_discussion(text):
        return False
        
    for pattern in SEEKER_PATTERNS:
        if re.search(pattern, text_lower):
            return False
            
    hiring_keywords = [
        "we are hiring", "we're hiring", "i'm hiring", "im hiring", "my team is hiring",
        "our team is hiring", "looking for a founding", "looking for a senior",
        "looking for an engineer", "looking for a developer", "join our team as",
        "join us as a", "open role:", "open position:", "actively recruiting for",
        "hiring update", "hiring alert",
        # Broader wording used in student / fresher posts. This is a cheap pre-filter;
        # with Claude configured, the model makes the final is-this-an-opening call.
        " is hiring", " are hiring", "now hiring", "hiring for", "#hiring", "hiring freshers",
        "hiring interns", "looking for interns", "looking for an intern", "looking for freshers",
        "internship opportunity", "internship opening", "job opening", "job opportunity",
        "openings for", "vacancy", "vacancies", "off campus drive", "off-campus drive",
        "walk-in drive", "applications are open", "send your resume", "share your resume",
        "share your cv", "drop your resume", "drop your cv",
    ]
    
    return any(kw in text_lower for kw in hiring_keywords)

def extract_linkedin_timestamp(post_url: str) -> Optional[datetime]:
    """Decodes the 64-bit snowflake ID from a LinkedIn URL to calculate creation time."""
    m = re.search(r'activity-(\d+)', post_url)
    if not m:
        return None
    act_id = int(m.group(1))
    ms = act_id >> 22
    try:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
    except Exception:
        return None

def is_post_fresh(post_url: str, max_age_days: float = 3.0) -> bool:
    """Verify post is within the allowed recency window (default: 3 days)."""
    dt = extract_linkedin_timestamp(post_url)
    if not dt:
        return True
    now = datetime.now(timezone.utc)
    age_days = (now - dt).total_seconds() / 86400.0
    return age_days <= max_age_days

def extract_tags(text: str) -> List[str]:
    """Identify relevant technology & seniority tags."""
    matched = []
    text_lower = re.sub(r"https?://\S+|@[\w.-]+|\b[\w-]+(?:\.[\w-]+)+/\S*", " ", text.lower())
    for tag in TECH_TAGS:
        pattern = r"(?<![\w.])" + re.escape(tag.lower()) + r"(?![\w])"
        if re.search(pattern, text_lower):
            matched.append(tag)
            
    if "remote" in text_lower or "anywhere" in text_lower or "wfh" in text_lower:
        if "Remote" not in matched:
            matched.append("Remote")
            
    return list(dict.fromkeys(matched))[:6]

INDIAN_CITIES = [
    "bengaluru", "bangalore", "hyderabad", "hyd", "pune", "mumbai", "bombay",
    "delhi", "new delhi", "ncr", "gurgaon", "gurugram", "noida", "chennai", "madras",
    "kolkata", "ahmedabad", "kochi", "cochin", "chandigarh", "jaipur", "indore"
]

INDIAN_TERMS = [
    "lpa", "lakhs", "lakh", "notice period", "immediate joiner", "c2h", "inr", "₹",
    "india remote", "pan india", "work from office (india)", "india", "indiajobs", "hiringindia"
]

def extract_location_and_market(text: str) -> tuple[str, str]:
    """
    Detects location and segments market into 'india' vs 'global'.
    Returns (location_string, market_category).
    """
    text_lower = text.lower()
    
    # 1. Check for specific Indian cities
    for city in INDIAN_CITIES:
        pattern = r"\b" + re.escape(city) + r"\b"
        if re.search(pattern, text_lower):
            clean_city = "Bengaluru" if city in ["bengaluru", "bangalore"] else \
                         "Hyderabad" if city in ["hyderabad", "hyd"] else \
                         "Delhi NCR" if city in ["delhi", "new delhi", "ncr", "gurgaon", "gurugram", "noida"] else \
                         "Chennai" if city in ["chennai", "madras"] else \
                         city.title()
                         
            is_remote = "remote" in text_lower or "wfh" in text_lower
            loc_str = f"Remote / Hybrid ({clean_city}, India)" if is_remote else f"{clean_city}, India"
            return loc_str, "india"

    # 2. Check for Indian hiring keywords (LPA, notice period, etc.)
    if any(re.search(r"\b" + re.escape(t) + r"\b", text_lower) for t in INDIAN_TERMS):
        is_remote = "remote" in text_lower or "wfh" in text_lower
        loc_str = "Remote (India)" if is_remote else "India (Various / Flexible)"
        return loc_str, "india"

    # 3. Check for specific Global cities
    global_cities = [
        ("San Francisco", "San Francisco, CA"),
        ("New York", "New York, NY"),
        ("London", "London, UK"),
        ("Berlin", "Berlin, Germany"),
        ("Singapore", "Singapore"),
        ("Austin", "Austin, TX"),
        ("Seattle", "Seattle, WA"),
        ("Toronto", "Toronto, Canada"),
        ("Abu Dhabi", "Abu Dhabi, UAE"),
        ("Dubai", "Dubai, UAE")
    ]
    for key, label in global_cities:
        if re.search(r"\b" + re.escape(key.lower()) + r"\b", text_lower):
            return label, "global"

    # 4. Check remote status
    if "us remote" in text_lower or "us only" in text_lower:
        return "Remote (US Only)", "global"
    if "remote" in text_lower or "anywhere" in text_lower or "wfh" in text_lower:
        return "Remote (Worldwide)", "global"

    # "hiring a Project Engineer II in Lone Tree, CO": an office in a US city
    m_us = _US_PLACE.search(text)
    if m_us:
        return f"{m_us.group(1)}, {m_us.group(2)}", "us"

    # Nothing says where: an empty location, never "remote" (that put office jobs on the remote list)
    return "", "global"

_US_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY "
              "NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC").split()
_US_PLACE = re.compile(r"\b(?:in|at|based in|located in)\s+([A-Z][a-z]+(?:\s[A-Z][a-z]+){0,2}),\s(" + "|".join(_US_STATES) + r")\b")

def extract_application_method(text: str) -> tuple[str, str]:
    """Find email address, external URL, or fallback to LinkedIn DM."""
    email_match = re.search(r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+", text)
    if email_match:
        email = email_match.group(0).rstrip(".")
        if not any(x in email.lower() for x in ["example.com", "yourdomain.com", "domain.com"]):
            return "email", email
            
    url_match = re.search(r"https?://(?:www\.)?(?:lever\.co|greenhouse\.io|workable\.com|notion\.site|ashbyhq\.com|forms\.gle)[^\s]+", text)
    if url_match:
        return "url", url_match.group(0).rstrip(".)\"'")
    # Any other link that isn't a social profile or post (a Workday page, a company careers page)
    for m in re.finditer(r"https?://[^\s]+", text):
        link = m.group(0).rstrip(".,)\"'")
        if not re.search(r"//(?:www\.)?(?:linkedin\.com|lnkd\.in|bsky\.app|x\.com|twitter\.com|t\.co)/", link):
            return "url", link

    return "dm", "Message the poster"

def clean_role_title(role: str) -> str:
    """Normalize and format role title with proper technical casing and hashtag un-mangling."""
    r = re.sub(r'^[^\w]+|[^\w\)\+]+$', '', role).strip()
    r = re.sub(r'\s*[\-–]\s*Fully\s*Remote', '', r, flags=re.IGNORECASE)
    r = re.sub(r'^(?:n\s+|for\s+a\s+|for\s+|a\s+|an\s+)', '', r, flags=re.IGNORECASE)
    r = re.sub(r'^(?:smart\s+|motivated\s+|strong\s+|skilled\s+)', '', r, flags=re.IGNORECASE)
    
    # Un-mangle concatenated LinkedIn hashtags & prefixes
    hashtag_fixes = [
        (r'(?i)softwareengineer', 'Software Engineer'),
        (r'(?i)frontendengineer', 'Frontend Engineer'),
        (r'(?i)backendengineer', 'Backend Engineer'),
        (r'(?i)fullstackdeveloper', 'Full Stack Developer'),
        (r'(?i)devopsengineer', 'DevOps Engineer'),
        (r'(?i)dataengineer', 'Data Engineer'),
        (r'(?i)aiengineer', 'AI Engineer'),
        (r'(?i)qaengineer', 'QA Engineer'),
        (r'(?i)freshersjobs?', ''),
        (r'(?i)jobupdates?', ''),
        (r'(?i)citihiring', ''),
        (r'(?i)sde1', 'SDE-1'),
        (r'(?i)sde2', 'SDE-2'),
        (r'(?i)sde3', 'SDE-3'),
        (r'(?i)reliancejio', 'Reliance Jio -'),
        (r'(?i)razorpay', 'Razorpay -'),
        (r'(?i)paypal hiring', 'PayPal -'),
        (r'(?i)mcafee hiring', 'McAfee -'),
        (r'(?i)citi\s+', 'Citi - '),
        (r'(?i)hpe\s+', 'HPE - ')
    ]
    for pattern, replacement in hashtag_fixes:
        r = re.sub(pattern, replacement, r)
    
    r = re.sub(r'\s+', ' ', r).strip(' -')
    
    words = r.split()
    cleaned = []
    for w in words:
        wu = w.upper()
        wl = w.lower()
        if wu in ['QA', 'AI', 'ML', 'SR', 'JR', 'UI', 'UX', 'BMS', 'IT', 'TVM', 'PHP', 'SQL', 'SDE-1', 'SDE-2', 'SDE-3', 'HPE',
                  'II', 'III', 'IV']:
            cleaned.append(wu)
        elif wl in ['.net', 'net']:
            cleaned.append('.NET')
        elif wl in ['c#']:
            cleaned.append('C#')
        elif wl in ['(banking)']:
            cleaned.append('(Banking)')
        elif wl in ['(kotlin)']:
            cleaned.append('(Kotlin)')
        else:
            cleaned.append(w.capitalize())
            
    return re.sub(r'\s+', ' ', " ".join(cleaned)).strip(' -')

def extract_role_title(text: str, url: str = "") -> str:
    """
    Extracts the exact role title from the post. Prioritizes the headline
    declared at the top of the post or in the URL slug over body text.
    """
    patterns = [
        r'(?:we\s+are\s+hiring|we\'re\s+hiring)\s*[:|–\-]\s*([^\n\r|!]+)',
        r'we\s+are\s+hiring\s+for\s+(?:the\s+)?([^\n\r|!]+)',
        r'hiring\s+alert\s*[:|–\-]\s*([^\n\r|!]+)',
        r'we\s+are\s+hiring\s+[–\-]\s*([^\n\r|!]+)',
        r'new\s+role\s+[–\-]\s*([^\n\r|!]+)',
        r'we\'re\s+hiring\s+a\s+([A-Za-z0-9\s\/\+\-]+?)\s+(?:at|in|to)\b',
        r'looking\s+for\s+(?:an?|our)?\s*([A-Za-z0-9\s\/\+\-]+?(?:Engineer|Developer|Designer|Architect|Lead))',
        # Short posts on X: "IOCOD is hiring a Growth Marketing Intern!", "We're hiring a Backend Developer (Python) in Pune"
        r'(?:is|are|we\'re|we\s+are)\s+hiring\s+(?:an?\s+)?([A-Za-z0-9\s\/\+\-]+?)(?=\s*(?:\(|!|\.|,|\bat\b|\bin\b|\bto\b|\bfor\b|$))',
    ]
    
    for p in patterns:
        m = re.search(p, text, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip()
            # Clean trailing location/meta e.g. 'Exp_6+years' or 'Location:Hyd'
            candidate = re.split(r'(\s+Exp|\s+Location|\s+Shift|\s*–\s*Fully\s*Remote|\s*\|\s*Bengaluru)', candidate, flags=re.IGNORECASE)[0].strip()
            candidate = clean_role_title(candidate)
            if 3 <= len(candidate) <= 45:
                return candidate
                
    # Fallback: Parse from URL slug
    m_slug = re.search(r'/posts/[^_/]+_([^-/]+(?:-[^-/]+)*)-activity-', url)
    if m_slug:
        slug = m_slug.group(1).lower()
        cleaned = re.sub(r'^(?:we-are-hiring|were-hiring|hiring-alert|hiring)-', '', slug)
        cleaned = re.sub(r'-(?:in-fremont|location|activity|remote|fully-remote|to-lead).*$', '', cleaned)
        words = [w.title() for w in cleaned.split('-') if w not in ['a', 'an', 'for', 'the']]
        if words:
            candidate = clean_role_title(" ".join(words))
            if any(k in candidate.lower() for k in VALID_ROLE_KEYWORDS):
                return candidate
                
    return ""

def extract_company_name(text: str, url: str = "", poster_name: str = "") -> str:
    """
    Extracts the authentic company name from post body, email domains,
    or author metadata. Never outputs 'Growing Tech Startup'.
    """
    # 1. Check 'Company: XYZ'
    m_comp = re.search(r'Company:\s*([^\n\r|\.\,]+)', text, re.IGNORECASE)
    if m_comp:
        cand = m_comp.group(1).strip()
        if 2 <= len(cand) <= 40:
            return cand
            
    # 2. Check 'XYZ is looking for' / 'XYZ is hiring'
    m_looking = re.search(r'([A-Z][A-Za-z0-9 \.\&]+?)\s+is\s+(?:looking\s+for|hiring)\b', text)
    if m_looking:
        cand = m_looking.group(1).strip()
        if 2 <= len(cand.split()) <= 4 and not any(w in cand.lower() for w in ['team', 'squad', 'company', 'recruiter', 'someone']):
            return cand

    # 3. Check 'at XYZ' or '@ XYZ'
    m_at = re.search(r'(?:at|@)\s+([A-Z][A-Za-z0-9\s\.\&]+?)(?:\s*\||\s*\n|\s*\.|\s*–)', text)
    if m_at:
        cand = m_at.group(1).strip()
        if ' at ' in cand:
            cand = cand.split(' at ')[-1].strip()
        if 2 <= len(cand.split()) <= 4 and not any(w in cand.lower() for w in ['least', 'most', 'our', 'the', 'my', 'remote', 'home', 'hyd', 'abu dhabi', 'bengaluru', 'bangalore', 'pune']):
            return cand

    # 4. Check corporate email domain
    m_email = re.search(r'@([a-zA-Z0-9\-]+)\.(?:com|io|co|ai|dev|org|net|tech)', text)
    if m_email:
        domain = m_email.group(1).lower()
        if domain not in ['gmail', 'yahoo', 'outlook', 'hotmail', 'proton', 'icloud', 'example']:
            known_domains = {
                'huconinnovations': 'Hucon Innovations',
                'bizofdev': 'Biz of Dev',
                'tvminfotech': 'TVM Infotech',
                'leadwebpraxis': 'Lead Web Praxis Media',
                'machconsultants': 'Mach Consultants'
            }
            return known_domains.get(domain, domain.title())

    # 5. Check if author in URL is a company
    m_url = re.search(r'/posts/([^_/]+)_', url)
    if m_url:
        author_slug = m_url.group(1).lower()
        comp_keywords = ['infotech', 'media', 'solutions', 'labs', 'studio', 'corp', 'pty', 'ltd', 'limited', 'recrenza', 'consulting', 'thermo-fisher']
        if any(k in author_slug for k in comp_keywords):
            cleaned = author_slug.replace('-', ' ').title()
            return cleaned.replace('Tvm', 'TVM')

    # 6. Check poster name in OG metadata if it is a company
    if poster_name:
        poster_clean = poster_name.strip()
        cities = ['bengaluru', 'bangalore', 'mumbai', 'delhi', 'pune', 'hyderabad', 'abu dhabi', 'chennai', 'remote']
        if not any(c in poster_clean.lower() for c in cities):
            if any(term in poster_clean.lower() for term in ['ltd', 'limited', 'inc', 'corp', 'solutions', 'media', 'infotech', 'consultancy', 'recrenza', 'studio', 'thermo fisher']):
                if ' at ' in poster_clean:
                    poster_clean = poster_clean.split(' at ')[-1].strip()
                return poster_clean
                
    # 7. Fallback to poster's personal name
    if poster_name:
        clean_poster = poster_name.split('\n')[0].strip()
        if '|' in clean_poster:
            clean_poster = clean_poster.split('|')[-1].strip()
        cities = ['bengaluru', 'bangalore', 'mumbai', 'delhi', 'pune', 'hyderabad', 'abu dhabi', 'chennai', 'remote']
        if not any(c in clean_poster.lower() for c in cities) and len(clean_poster.split()) <= 4:
            return clean_poster

    # 8. Check poster headline / title
    m_author = re.search(r'\|\s*([A-Za-z\s]+?)(?:\s*\||\s*\n|$)', text)
    if m_author:
        cand_author = m_author.group(1).strip()
        if 2 <= len(cand_author.split()) <= 3 and not any(w in cand_author.lower() for w in ['comment', 'like', 'hiring', 'recruiter']):
            return cand_author

    return "Direct Hire"

def extract_direct_email(text: str) -> str:
    """Extract candidate application email address from post text."""
    emails = re.findall(r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+', text)
    valid = []
    for e in emails:
        # Strip trailing degree abbreviations attached without spaces (e.g. .inB.Tech -> .in)
        cleaned = re.sub(r'(?i)(?:b\.?tech|m\.?tech|mba|b\.?e\.?|mca).*$', '', e).strip('.-_')
        if not any(x in cleaned.lower() for x in ['example.com', 'linkedin.com', 'reply', 'donotreply', 'support@']):
            if '.' in cleaned.split('@')[-1] and len(cleaned.split('@')[-1].split('.')[-1]) >= 2:
                valid.append(cleaned)
    return valid[0] if valid else ""

def classify_poster_type(headline: str, company: str, text: str) -> str:
    """Categorize poster into 'founder', 'company' (direct in-house HR), or 'agency'."""
    comb = f"{headline} {company} {text}".lower()
    if re.search(r'\b(?:founder|co-founder|founding|ceo|cto|head of engineering|vp of engineering)\b', comb):
        return "founder"
    if re.search(r'\b(?:staffing|consultancy|consulting|recruitment|manpower|recruiter at|talent partner|hr consultant)\b', comb):
        return "agency"
    return "company"

def extract_experience_level(text: str) -> str:
    """Extract experience requirement tag."""
    t_low = text.lower()
    if re.search(r'\b(?:intern|internship)\b', t_low):
        return "Internship"
    if re.search(r'\b(?:fresher|freshers|0-1|0 to 1|entry level|trainee|2024 batch|2025 batch)\b', t_low):
        return "Freshers / 0-1y"
    
    m_exp = re.search(r'(?i)(?:exp(?:erience)?|yoe)[\s_:]*(\d+[\+]?\s*(?:-\s*\d+)?\s*(?:years?|yrs?|yr)?)', text)
    if m_exp:
        val = m_exp.group(1).strip()
        return f"{val} YOE" if not val.lower().endswith(('yoe', 'years', 'yrs')) else val
        
    if re.search(r'\b(?:lead|staff|principal|director|architect|6\+|7\+|8\+|10\+)\b', t_low):
        return "5+ YOE (Senior)"
    if re.search(r'\b(?:senior|sr\.?|3-5|3 to 5|4\+)\b', t_low):
        return "3-5 YOE (Mid-Senior)"
    if re.search(r'\b(?:1-3|1 to 3|2\+|junior|jr\.?)\b', t_low):
        return "1-3 YOE"
    return ""

def extract_salary(text: str) -> str:
    """Extract salary / compensation if explicitly stated."""
    # LPA
    m_lpa = re.search(r'(?i)\b(\d+(?:\.\d+)?\s*(?:-|to)?\s*\d*(?:\.\d+)?\s*(?:lpa|lakhs?))\b', text)
    if m_lpa:
        return m_lpa.group(1).upper()
    # Monthly INR
    m_inr = re.search(r'(₹\s*\d+[\d,]*(?:\s*(?:k|thousand|lakhs?))?(?:\s*(?:/|per)\s*(?:mo|month))?)', text)
    if m_inr:
        return m_inr.group(1).strip()
    # USD
    m_usd = re.search(r'(\$\d+[\d,]*k?(?:\s*-\s*\$?\d+[\d,]*k?)?(?:\s*(?:/|per)\s*yr)?)', text)
    if m_usd:
        return m_usd.group(1).strip()
    return ""

def generate_multi_pitch(role: str, company: str, poster_name: str, tags: List[str], email: str = "") -> Dict[str, str]:
    """Generate 3 distinct, high-converting outreach pitch styles."""
    fname = poster_name.split()[0] if poster_name else "there"
    skills = ", ".join(tags[:3]) if tags else "modern software engineering"
    
    return {
        "portfolio": (
            f"Hi {fname}, saw your post regarding the {role} role at {company}. "
            f"I specialize in {skills} and have built production systems solving similar challenges. "
            f"Here are 2 relevant examples of my work: [Project 1 Link] & [Project 2 Link]. "
            f"Would love to chat if there's a strong fit!"
        ),
        "immediate": (
            f"Hi {fname}, reaching out regarding the {role} opening at {company}. "
            f"I have hands-on experience across {skills} and am an immediate joiner (available to start in 0-15 days). "
            f"My resume and key metrics are ready—would love to connect for 5 mins!"
        ),
        "senior": (
            f"Hi {fname}, noticed you're hiring for {role} at {company}. "
            f"Over the last several years, I've designed and scaled systems with {skills}, focusing on reliability, distributed architecture, and velocity. "
            f"I'd love to share architecture highlights and see how I can help accelerate your roadmap."
        )
    }

def generate_cold_dm_pitch(role: str, company: str, poster_name: str, tags: List[str]) -> str:
    """Generate default cold pitch string (with JSON payload for multi-pitch)."""
    pitches = generate_multi_pitch(role, company, poster_name, tags)
    return json.dumps(pitches)

def parse_job_post(
    raw_text: str,
    post_url: str,
    poster_name: str = "",
    poster_headline: str = "",
    poster_url: str = "",
    ai_api_key: Optional[str] = None,
    max_age_days: float = 3.0
) -> Optional[Dict[str, Any]]:
    """
    Main extraction pipeline. Converts post data into clean job schema.
    Returns None if the post is stale, a rant, or not a genuine tech opening.
    """
    if not is_post_fresh(post_url, max_age_days=max_age_days):
        return None
        
    if is_rant_or_discussion(raw_text):
        return None
        
    if not is_hiring_post(raw_text):
        return None
        
    role = extract_role_title(raw_text, post_url)
    if not role or role.lower() in INVALID_GENERIC_TITLES:
        return None
        
    if not any(kw in role.lower() for kw in VALID_ROLE_KEYWORDS):
        return None
        
    company = extract_company_name(raw_text, post_url, poster_name)
    if not poster_name and company != "Direct Hire":
        poster_name = company
        
    location, market = extract_location_and_market(raw_text + " " + post_url)
    apply_type, apply_contact = extract_application_method(raw_text)
    tags = extract_tags(raw_text + " " + post_url)
    direct_email = extract_direct_email(raw_text)
    poster_type = classify_poster_type(poster_headline, company, raw_text)
    experience_level = extract_experience_level(raw_text)
    salary_range = extract_salary(raw_text)
    
    # 2-sentence crisp summary
    sentences = [s.strip() for s in re.split(r"[.\n!]+", raw_text) if len(s.strip()) > 20]
    summary = " ".join(sentences[:2]) if sentences else raw_text[:180].strip()
    if len(summary) > 280:
        summary = summary[:277] + "..."
        
    cold_dm = generate_cold_dm_pitch(role, company, poster_name, tags)
    
    dt = extract_linkedin_timestamp(post_url)
    posted_at_iso = dt.isoformat() if dt else datetime.now(timezone.utc).isoformat()
    
    return {
        "title": role,
        "company": company,
        "location": location,
        "market": market,
        "poster_name": poster_name,
        "poster_title": poster_headline or company,
        "poster_url": poster_url,
        "post_url": post_url,
        "raw_text": raw_text.strip(),
        "summary": summary,
        "apply_type": apply_type,
        "apply_contact": apply_contact,
        "tags": tags,
        "cold_dm_pitch": cold_dm,
        "direct_email": direct_email,
        "poster_type": poster_type,
        "experience_level": experience_level,
        "salary_range": salary_range,
        "source": "linkedin",
        "is_featured": 0,
        "posted_to_telegram": 0,
        "created_at": posted_at_iso,
        "posted_at": posted_at_iso
    }

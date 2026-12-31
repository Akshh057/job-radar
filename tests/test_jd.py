"""The job page shows what a post asks for, not the whole post."""

from sonar import jd
from tests.factories import make_job
from tests.test_web import client  # noqa: F401

LEVER_FLAT = (
    "Intern - Talent Acquisition at Paytm\nLocation: Gurugram, Haryana\n\n"
    "About Paytm Paytm is India's leading mobile payments and financial services distribution company. "
    "Paytm 's mission is to serve half a billion Indians.\n\n"
    " Key Responsibilities Candidate Sourcing: Leverage job boards and social channels to source candidates. "
    "Interview Coordination: Manage scheduling of interviews. \n"
    " Required Qualifications Pursuing or recently completed a Bachelor’s or Master’s degree. Strong written and "
    "verbal communication skills with an ability to engage candidates professionally. Basic proficiency in MS Office / "
    "Google Workspace (Sheets, Docs, Slides). Preferred Qualifications Prior internship experience in HR or recruitment. \n"
    " Benefits Health insurance and a fun team."
)

SOCIAL = """#hiring #internship #freshers | Priyanka Kumari

🚀 WE'RE HIRING | Business Development Intern
Company: Redian Software
Redian Software is hiring enthusiastic and motivated Business Development Interns who are eager to learn.
🎯 Key Responsibilities:
Identify potential clients through LinkedIn and online research.
Generate leads through cold calling.
🎓 Who Can Apply?
Freshers and recent college graduates are welcome!
Good verbal and written communication skills in English.
Basic knowledge of MS Excel or Google Sheets.
✨ Why Join Redian Software?
Gain hands-on experience in IT Sales.
📩 Interested candidates can share their resumes at: talent@rediansoftware.com
"""


def test_flattened_career_page_keeps_only_the_requirements():
    got = jd.requirements(LEVER_FLAT)
    assert "Pursuing or recently completed a Bachelor's or Master's degree." in got
    assert "Prior internship experience in HR or recruitment." in got
    assert any("MS Office" in b for b in got)
    text = " ".join(got)
    assert "mobile payments" not in text and "Leverage job boards" not in text and "insurance" not in text


def test_social_post_keeps_who_can_apply_and_drops_the_rest():
    got = jd.requirements(SOCIAL)
    assert got == ["Freshers and recent college graduates are welcome!",
                   "Good verbal and written communication skills in English.",
                   "Basic knowledge of MS Excel or Google Sheets."]


def test_inline_bullets_and_label_lines():
    text = ("About the role: handle customer chats.\n"
            "Superpowers/ Skills that will help you succeed in this role: ● High level of drive ● 1+ years' experience "
            "in social media escalations ● Strong problem-solving skills\n"
            "Educational Qualification: Any Graduate.")
    assert jd.requirements(text) == ["High level of drive", "1+ years' experience in social media escalations",
                                     "Strong problem-solving skills", "Educational qualification: Any Graduate."]


def test_post_without_requirements_gives_nothing():
    assert jd.requirements("Stripe is Hiring: Software Engineer Intern\n\nLocation: Bengaluru\n🔗 Apply Here:\n"
                           "https://lnkd.in/x\n\n📢 Follow me for more | 51 comments on LinkedIn") == []


def test_job_page_shows_the_whole_post_in_sections(client):
    import html
    import re

    jid = make_job(raw_text=SOCIAL, title="Business Development Intern", company="Redian Software", skills=["sales", "excel"], is_hidden=True)
    page = client.get(f"/jobs/{jid}").text
    page = html.unescape(re.sub(r"<script.*?</script>", "", page, flags=re.S))  # what people see, not what Google is told
    order = ["What the post says", "What you'll do", "Generate leads through cold calling.", "What they're asking for",
             "<li>Basic knowledge of MS Excel or Google Sheets.</li>", "What you get", "How to apply"]
    at = [page.index(x) for x in order]
    assert at == sorted(at), order
    assert "WE'RE HIRING |" not in page.split('class="jd-body"')[1]
    assert "talent@rediansoftware.com" not in page  # the contact stays locked inside the sections too


LISTED = """Support Agent at Acme
Location: Remote

Acme is a leading platform for shops, founded in 2015.
We need someone calm to answer our customers.
What you'll do
Answer emails
Write help pages
Interested? Send your CV to jobs@acme.test
SHIFT HOURS
5:00 AM to 3:30 PM on weekdays, with a paid break in the middle of the day.
Requirements
2+ years in support
Benefits
Paid leave
Acme is an equal opportunity employer and hires without regard to race, colour, religion, sex or national origin.
"""


def test_sections_put_the_job_before_the_company_and_the_legal_text_last():
    got = jd.sections(LISTED, "Support Agent", "Acme")
    assert [s["kind"] for s in got] == ["role", "do", "need", "get", "how", "about", "legal"]
    by = {s["kind"]: s["blocks"] for s in got}
    assert by["role"] == [("p", "We need someone calm to answer our customers.")]
    assert by["do"] == [("ul", ["Answer emails", "Write help pages"])]
    assert by["about"][0][1].startswith("Acme is a leading platform") and "equal opportunity" in by["legal"][0][1]
    assert ("h", "SHIFT HOURS") in by["how"]


def test_nothing_in_a_post_is_lost_or_reworded():
    said = " ".join(x for s in jd.sections(LISTED, "Support Agent", "Acme") for t, b in s["blocks"] for x in (b if t == "ul" else [b]))
    for line in LISTED.splitlines()[3:]:
        if line and line not in ("What you'll do", "Requirements", "Benefits"):
            assert line in said, line
    assert jd.sections("", "X", "Y") == []


def test_job_page_says_whether_the_visitor_may_apply(client):
    jid = make_job("https://himalayas.app/j/1", title="Support Agent", company="Acme", remote=True, open_to=["in", "ph"], source="himalayas",
                   is_hidden=False, location="India, Philippines (Remote)", cities=[], raw_text=LISTED, direct_email="")
    page = lambda cc, ua="Mozilla/5.0 Chrome/140": client.get(f"/jobs/{jid}", headers={"cf-ipcountry": cc, "user-agent": ua}).text
    assert "Open to people in India" in page("IN") and "India and Philippines" in page("IN")
    assert "Not open to people in Nigeria. Only for: India and Philippines." in page("NG")
    assert "jd-fit" not in page("US", "Mozilla/5.0 (compatible; GPTBot/1.2)")  # one stored copy serves every crawler
    assert "Apply on Himalayas" in page("IN") and "Apply on their site" not in page("IN")

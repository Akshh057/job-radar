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


def test_job_page_shows_requirements_and_folds_the_full_post(client):
    jid = make_job(raw_text=SOCIAL, summary="Business development intern in Noida.", skills=["sales", "excel"])
    page = client.get(f"/jobs/{jid}").text
    assert "What they're asking for" in page
    assert "<li>Basic knowledge of MS Excel or Google Sheets.</li>" in page
    assert '<details class="jd-full">' in page  # the full post is still there, folded away
    assert page.index("Basic knowledge of MS Excel") < page.index('<details class="jd-full">')

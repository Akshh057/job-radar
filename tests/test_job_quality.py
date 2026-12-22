"""Job lists show real titles, the right group, the right experience, one row per opening, and logos."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from sonar import quality
from sonar.db import session_scope
from sonar.models import CompanyLogo, Job
from sonar.services import logos
from sonar.web.app import app
from sonar.web.routes_public import _query_jobs
from tests.factories import make_job


def _post(title, text, company="Acme", poster="Riya"):
    return quality.work_out(title, company, text, listed=False, poster_name=poster)


@pytest.mark.parametrize("title,text,want", [
    ("Open role", "#stripe #hiring\nStripe IS Hiring!\nPosition: Software Engineer, New Grad\nLocation: Bengaluru", "Software Engineer, New Grad"),
    ("Open role", "🎯 Full Stack Engineer II - Infrastructure Team (Remote)\n🏢 CrowdStrike", "Full Stack Engineer II - Infrastructure Team (Remote)"),
    ("Mailermen Hiring Software Engineer", "", "Software Engineer"),
    ("Urgenthiring Hiring Frontenddeveloper", "", "Frontend Developer"),
    ("Talented And Passionate Backend Developer", "", "Backend Developer"),
    ("The Software Engineer Intern Role", "", "Software Engineer Intern"),
])
def test_titles_are_repaired(title, text, want):
    w = _post(title, text)
    assert w["title"] == want
    assert w["rank"] != quality.UNLISTED


@pytest.mark.parametrize("title", ["Open role", "Im Hiring At Olive AI And Ill Give You", "Young People Fear AI Is Taking Their Jobs",
                                   "Qatarjobs Qatarhiring", "Chennai", "Engineer"])
def test_titles_that_say_nothing_are_not_listed(title):
    assert _post(title, "we are growing, link in bio")["rank"] == quality.UNLISTED


@pytest.mark.parametrize("title", ["eAxle System engineer_Performance", "eAxle validation engineer", "eAxle Function Safety Engineer",
                                   "Senior Avionics Electrical Engineer", "Commissioning Field Technician II", "Fiber Splicing Technician"])
def test_physical_engineering_is_not_tech(title):
    assert quality.work_out(title, "Bosch Group", "software python testing", listed=True)["field"] == "other"


@pytest.mark.parametrize("title,rank", [("Full Stack Engineer", 1), ("AI Engineer", 1), ("Data Engineer", 1), ("Avionics Software Engineer", 1),
                                        ("Amazon Connect Developer", 2), ("Product Manager", 2), ("Senior Engineering Manager", 2)])
def test_core_software_ranks_first(title, rank):
    w = quality.work_out(title, "Acme", "", listed=True)
    assert (w["field"], w["rank"]) == ("tech", rank)


@pytest.mark.parametrize("title,level,years,want", [
    ("Staff Software Engineer", "experienced", 2, 8), ("Senior Engineering Manager", "", None, 8), ("Senior Software Engineer", "", None, 5),
    ("Senior Software Engineer", "experienced", 4, 4), ("Software Engineer II", "", None, 2), ("Software Engineer Intern", "", None, 0),
    ("Software Engineer", "fresher", None, 0), ("Software Engineer", "", None, None), ("Backend Engineer", "experienced", 3, 3),
    ("Member of Technical Staff", "", None, None),
])
def test_years_needed(title, level, years, want):
    assert quality.years_needed(title, level, years) == want


def test_the_person_who_posted_is_not_the_company():
    assert _post("Data Engineer", "", company="Krishnan Doyle", poster="Krishnan Doyle")["company"] == ""
    assert _post("Data Engineer", "", company="Eames Consulting", poster="Eames Consulting")["company"] == "Eames Consulting"


def _board(n, title, company="Acme", hours=1, **kw):
    jid = make_job(url=f"https://boards.example/{n}", title=title, company=company, source="greenhouse", is_hidden=False,
                   role_category="software", job_type="full_time", level=kw.pop("level", ""), location="Remote", raw_text="",
                   summary=kw.pop("summary", ""), posted_at=datetime.now(timezone.utc) - timedelta(minutes=hours), **kw)
    return jid


def _rework():
    with session_scope() as s:
        quality.backfill(s)


def _titles(**f):
    with session_scope() as s:
        jobs, total = _query_jobs(s, **f)
        return [j.title for j in jobs], total


def test_one_opening_in_many_cities_shows_once_but_stays_in_each_city():
    for i, c in enumerate(("Tampa, FL, USA", "Miami, FL, USA", "Dayton, OH, USA")):
        _board(i, f"Software Engineer, AI Data - {c}", "Speechify", hours=i + 1, cities=["Miami"] if "Miami" in c else [])
    _rework()
    assert _titles()[1] == 1
    assert _titles(city="Miami")[1] == 1


def test_search_puts_title_matches_first():
    _board(1, "Senior Field Engineer", hours=1, summary="Works with the data engineer team")
    _board(2, "Data Engineer", "Beta", hours=60 * 24 * 3)
    _rework()
    assert _titles(q="data engineer")[0][0] == "Data Engineer"
    assert _titles(q="fullstack")[1] == 0


def test_a_plain_search_does_not_lead_with_staff_roles():
    _board(1, "Principal Software Engineer", "A", hours=0)
    _board(2, "Software Engineer", "B", hours=0)
    _rework()
    with session_scope() as s:  # same moment, so midnight can't put them on different days
        for j in s.query(Job):
            j.posted_at = datetime.now(timezone.utc) - timedelta(seconds=j.title.startswith("Soft"))
    assert _titles(q="software engineer")[0] == ["Software Engineer", "Principal Software Engineer"]
    assert _titles(q="principal software engineer")[0] == ["Principal Software Engineer"]


def test_full_stack_spellings_match():
    _board(1, "Full Stack Developer")
    _rework()
    assert _titles(q="fullstack developer")[1] == 1


def test_one_company_cannot_fill_the_page():
    # Pinned to one day so midnight can't split the jobs.
    for i in range(6):
        _board(i, f"Backend Engineer {'ABCDEF'[i]}team", "Bosch Group", hours=0)
    _board(9, "Frontend Engineer", "Citi", hours=0)
    _rework()
    with session_scope() as s:
        first = [j.company for j in _query_jobs(s, field="tech")[0]][:3]
    assert "Citi" in first


def test_experience_chips_and_fresher_page():
    _board(1, "Software Engineer Trainee", "A")
    _board(2, "Backend Engineer", "B", min_years=3, level="experienced")
    _board(3, "Staff Software Engineer", "C")
    _board(4, "Software Engineer", "D")
    _rework()
    assert _titles(exp="0-1")[0] == ["Software Engineer Trainee"]
    assert set(_titles(exp="2-4")[0]) == {"Backend Engineer", "Software Engineer"}
    assert _titles(exp="8+")[0] == ["Staff Software Engineer"]
    page = TestClient(app).get("/jobs?exp=2-4").text
    assert "2–4 years" in page and "Backend Engineer" in page and "Staff Software Engineer" not in page


def test_logo_is_shown_and_served_or_a_letter():
    png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + (64).to_bytes(4, "big") * 2 + b"rest"
    _board(1, "Backend Engineer", "Stripe Inc")
    _board(2, "Backend Engineer", "Nologo")
    with session_scope() as s:
        s.add(CompanyLogo(company_key="stripe", company="Stripe", image=png, mime="image/png"))
    logos.clear_cache()
    c = TestClient(app)
    page = c.get("/jobs").text
    assert 'src="/logo/stripe"' in page and "/logo/nologo" not in page
    r = c.get("/logo/stripe")
    assert r.status_code == 200 and r.content == png and r.headers["content-type"] == "image/png"
    assert c.get("/logo/nologo").status_code == 404
    logos.clear_cache()


def test_only_real_images_and_known_hosts_are_kept():
    assert logos.image_type(b"<svg xmlns='http://www.w3.org/2000/svg'><script>") == ""
    assert logos.image_type(b"<html>") == ""
    with session_scope() as s:
        logos.want(s, "Acme", "http://169.254.169.254/latest/meta-data")
        s.flush()
        assert s.get(CompanyLogo, "acme").source_url == ""


def test_a_wrong_company_logo_is_never_guessed():
    class Client:
        def get(self, url, params=None):
            class R:
                status_code = 200
                def json(self):
                    return [{"name": "Acme Fan", "domain": "acmefan.com"}, {"name": "Acme", "domain": "ac-me.cn"}]
            return R()
    assert logos.find_domain(Client(), "Acme") == ""


def test_rework_keeps_stored_jobs_current():
    jid = _board(1, "eAxle System engineer_Performance", "Bosch Group", field="tech")
    _rework()
    with session_scope() as s:
        j = s.get(Job, jid)
        assert (j.field, j.quality_v, j.title) == ("other", quality.VERSION, "eAxle System engineer Performance")

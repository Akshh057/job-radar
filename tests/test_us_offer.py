"""The US offer: $10 a month or $5 a week, visa sponsorship read from postings, US career pages."""

import pytest
from fastapi.testclient import TestClient

from sonar import matching, payments, quality, visa
from sonar.db import session_scope
from sonar.models import Job, Profile
from sonar.sources import boards
from sonar.web.app import app
from tests.factories import make_job


@pytest.mark.parametrize("text,want", [
    ("Visa sponsorship: We do sponsor visas! However, we aren't able to successfully sponsor visas for every role.", "yes"),
    ("H-1B visa sponsorship available for qualified candidates", "yes"),
    ("We're able to sponsor visas for the right candidate.", "yes"),
    ("Visa Sponsorship & relocation support", "yes"),
    ("Must be legally authorized to work in the U.S. without sponsorship now or in the future.", "no"),
    ("We are unable to sponsor or take over sponsorship of an employment visa at this time.", "no"),
    ("Is Sponsorship Available? No", "no"),
    ("Will you now or in the future require visa sponsorship?", ""),
    ("Provide executive sponsorship and company-sponsored lunches.", ""),
    ("Experience with Visa and Mastercard rules and support for merchants.", ""),
    ("", ""),
])
def test_visa_is_read_from_the_posting(text, want):
    assert visa.offers(text) == want


def test_jobs_about_visas_do_not_count_as_offering_one():
    assert visa.offers("Provide H-1B visa support to our clients.", "Immigration Paralegal") == ""


def _us(n, title, text, company):
    return make_job(url=f"https://boards.example/us{n}", title=title, company=company, source="greenhouse", is_hidden=False,
                    market="us", role_category="software", job_type="full_time", level="", location="New York", cities=["New York"],
                    raw_text=text, summary="", direct_email="")


def test_visa_page_and_filter():
    _us(1, "Backend Engineer", "We sponsor visas.", "Yesco")
    _us(2, "Frontend Engineer", "We do not sponsor visas.", "Noco")
    _us(3, "Data Engineer", "Great team.", "Silentco")
    with session_scope() as s:
        quality.backfill(s)
    c = TestClient(app)
    page = c.get("/visa-sponsorship-jobs").text
    assert "Yesco" in page and "Noco" not in page and "Silentco" not in page and "Sponsors visas" in page
    lst = c.get("/jobs?market=us&visa=1").text
    assert "Yesco" in lst and "Silentco" in lst and "Noco" not in lst
    assert lst.index("Yesco") < lst.index("Silentco")
    assert "I need visa sponsorship" in c.get("/jobs?market=us").text
    assert "I need visa sponsorship" not in c.get("/jobs?market=india").text


def test_people_who_need_a_visa_are_not_sent_jobs_that_refuse():
    jid = _us(1, "Backend Engineer", "We do not sponsor visas.", "Noco")
    with session_scope() as s:
        quality.backfill(s)
        job = s.get(Job, jid)
        p = Profile(user_id=0, roles=["software"], markets=["us"], skills=["python"], cities=[], job_types=["full_time"],
                    remote_ok=True, tracks=[], hidden_words=[], min_stipend=0, needs_visa=True, job_field="", resume_text="")
        assert matching.score(job, p).blocked == "doesn't sponsor visas"
        p.needs_visa = False
        assert matching.score(job, p).blocked != "doesn't sponsor visas"


def test_usd_prices():
    assert (payments.price("pro_week_usd"), payments.price("pro_month_usd")) == ("$5", "$10")


def test_a_checkout_opened_at_the_old_price_still_counts():
    with session_scope() as s:
        p = payments.Payment(kind="pro_month_usd", email="a@b.com", amount=1900, currency="USD")
        s.add(p)
        s.flush()
        pay, why = payments.confirm(s, {"payment_id": "pay_old", "status": "succeeded", "total_amount": 1000, "currency": "USD",
                                        "metadata": {"payment_ref": str(p.id)}, "customer": {"email": "a@b.com"}})
        assert why == "" and pay.status == "paid"


def test_every_listed_board_is_unique_and_us_roles_skip_the_ai():
    listed = boards.load_boards()
    assert len(listed) == len(set(listed)) and len(listed) > 300
    assert not boards._raw("greenhouse", "Lyft", "Software Engineer Intern", "New York, NY", "u", "", None)["entry"]
    assert boards._raw("greenhouse", "Lyft", "Software Engineer Intern", "Bengaluru, India", "u", "", None)["entry"]

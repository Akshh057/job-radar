"""What a visitor sees in a job list: named companies, a mix of them, open jobs, and pay that means something."""

from datetime import datetime, timedelta, timezone



from sonar.db import session_scope
from sonar.models import Job
from sonar.web.deps import pay_short
from tests.factories import make_job
from tests.test_web import client  # noqa: F401  (fixture)


def _ago(**kw):
    return datetime.now(timezone.utc) - timedelta(**kw)


def test_jobs_without_a_company_stay_off_the_lists(client):
    make_job("https://example.com/named", title="Data Analyst", company="Acme")
    jid = make_job("https://example.com/nameless", title="Secret Analyst", company="")
    page = client.get("/jobs").text
    assert "Data Analyst" in page and "Secret Analyst" not in page and "1 job<span" in page
    assert client.get(f"/jobs/{jid}").status_code == 200  # its own page still opens


def test_one_company_takes_two_rows_and_links_to_the_rest(client):
    for i in range(6):
        make_job(f"https://example.com/g{i}", title=f"Analyst Number {i}", company="G2i")
    make_job("https://example.com/other", title="Product Analyst", company="Acme")
    page = client.get("/jobs").text
    assert page.count("<b>G2i</b>") == 2 and "4 more at G2i" in page and 'href="/hiring/g2i"' in page
    assert "7 jobs<span" in page and "Product Analyst" in page
    assert client.get("/jobs?q=analyst").text.count("<b>G2i</b>") == 6  # a search shows everything


def test_remote_jobs_stay_while_open_and_leave_when_closed(client):
    base = dict(remote=True, open_to=["*"], cities=[], location="Remote", market="global", source="himalayas", is_hidden=False)
    make_job("https://example.com/r1", title="Old But Open", company="A1", posted_at=_ago(days=50), open_until=_ago(days=-3), **base)
    make_job("https://example.com/r2", title="Old And Unknown", company="A2", posted_at=_ago(days=50), **base)
    make_job("https://example.com/r3", title="New But Closed", company="A3", posted_at=_ago(days=2), open_until=_ago(hours=1), **base)
    make_job("https://example.com/r4", title="New And Open", company="A4", posted_at=_ago(days=2), **base)
    page = client.get("/remote-jobs-in/worldwide").text
    assert "Old But Open" in page and "New And Open" in page
    assert "Old And Unknown" not in page and "New But Closed" not in page


def test_commission_only_jobs_come_after_the_days_others(client):
    base = dict(remote=True, open_to=["*"], cities=[], location="Remote", market="global", source="himalayas", is_hidden=False)
    make_job("https://example.com/c1", title="Sales Executive (Commission-Based)", company="A1", posted_at=_ago(minutes=5), **base)
    make_job("https://example.com/c2", title="Support Agent", company="A2", posted_at=_ago(minutes=50), **base)
    page = client.get("/remote-jobs-in/worldwide?ref=x").text
    assert page.index("Support Agent") < page.index("Commission-Based") and "pick-clear" not in page  # ?ref= is no filter


def test_company_names_lose_a_stray_comma():
    from sonar import quality

    assert quality.company_name("Alkira,") == "Alkira" and quality.company_name("DocXtract ") == "DocXtract"


def test_pay_without_a_period_is_not_shown():
    assert pay_short("$100") == "" and pay_short("$15–$30") == "" and pay_short("Competitive") == ""
    assert pay_short("₹20,000/mo") == "₹20,000/mo"
    assert pay_short("$15–$30/hr") == "$15–$30/hr" and pay_short("$120,000 – $150,000") == "$120K–$150K"


def test_a_job_seen_again_is_marked_open_for_longer():
    from sonar.tasks import _fan_out

    jid = make_job("https://example.com/seen", open_until=_ago(hours=1))
    until = datetime.now(timezone.utc) + timedelta(days=4)
    assert _fan_out([{"post_url": "https://example.com/seen", "open_until": until}], "boards") == 0
    with session_scope() as s:
        assert s.get(Job, jid).open_until == until


def test_backfill_adds_and_refreshes_without_alerting_anyone(monkeypatch):
    from sqlalchemy import select

    from sonar.models import Task
    from sonar.services import backfill_remote
    from sonar.sources import feeds

    now = datetime.now(timezone.utc)

    def job(n, places, days):
        return {"title": f"Support Agent {n}", "companyName": f"Co {n}", "guid": f"https://himalayas.app/j/{n}", "locationRestrictions": places,
                "description": "Help our customers.", "pubDate": (now - timedelta(days=days)).timestamp(), "expiryDate": (now + timedelta(days=20)).timestamp()}

    make_job("https://himalayas.app/j/9", company="Co 9", remote=True, open_to=["al"])
    pages = [("c2", [job(1, ["Nigeria", "Kenya", "Ghana", "Uganda"], 5), job(2, ["United States"], 5), job(9, ["Albania", "Kenya"], 5)]),
             ("", [job(3, [], 40), job(4, ["Kenya"], 200)])]
    monkeypatch.setattr(feeds, "himalayas_pages", lambda c, n, cursor="": iter([pages[1] if cursor else pages[0]]))
    out = backfill_remote.run(pause=0)
    assert out["added"] == 2 and out["refreshed"] == 1
    with session_scope() as s:
        got = {j.title: j for j in s.scalars(select(Job))}
        assert set(got["Support Agent 1"].open_to) == {"ng", "ke", "gh", "ug"} and got["Support Agent 1"].open_until
        assert "Support Agent 2" not in got and "Support Agent 4" not in got
        assert s.scalar(select(Job.open_to).where(Job.post_url == "https://himalayas.app/j/9")) == ["al", "ke"]
        assert not s.scalars(select(Task.kind)).all()


def test_remote_company_file_gives_real_names(tmp_path):
    from sonar.sources import boards

    f = tmp_path / "b.txt"
    f.write_text("# note\nashby:lilt-production | LILT\n")
    assert boards.load_boards(f) == [("ashby", "lilt-production")] and boards.NAMES[("ashby", "lilt-production")] == "LILT"
    fetched = [boards._raw("ashby", "Lilt-Production", "Linguist", "Spain (remote)", "https://x.test/1", "d", None)]
    boards.FETCHERS["ashby"], real = (lambda n, c: fetched), boards.FETCHERS["ashby"]
    try:
        p = boards.board_posts([("ashby", "lilt-production")])[0]
    finally:
        boards.FETCHERS["ashby"] = real
    assert p["company"] == "LILT" and p["raw_text"].startswith("Linguist at LILT\n") and p["open_until"]


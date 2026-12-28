"""Whole career pages, read in bulk once a day (sonar.services.board_sync)."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import func, select

from sonar.db import session_scope
from sonar.models import Job, Task
from sonar.services import board_sync
from sonar.sources import boards
from sonar.web.app import app

NOW = datetime.now(timezone.utc)


def _ago(days):
    return (NOW - timedelta(days=days)).isoformat()


POSTINGS = [
    {"id": "744000000000001", "name": "Java Developer", "releasedDate": _ago(2), "company": {"name": "Acme"},
     "location": {"country": "in", "fullLocation": "Pune, India"}},
    {"id": "744000000000002", "name": "Finance Manager", "releasedDate": _ago(60), "company": {"name": "Acme"},
     "location": {"country": "ng", "fullLocation": "Lagos, Nigeria"}},
    {"id": "744000000000003", "name": "PHP Developer", "releasedDate": _ago(900), "company": {"name": "Acme"},
     "location": {"country": "in", "fullLocation": "Noida, India"}},
    {"id": "744000000000004", "name": "Paid Focus Group Research Participant", "releasedDate": _ago(1),
     "company": {"name": "Acme"}, "location": {"country": "us", "fullLocation": "Austin, TX, United States"}},
]


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    return TestClient(app)


@pytest.fixture
def web(monkeypatch):
    calls = []

    def answer(req):
        path = req.url.path
        calls.append(path)
        if path.endswith("/postings"):
            return httpx.Response(200, json={"totalFound": len(POSTINGS), "content": POSTINGS})
        i = path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"postingUrl": f"https://jobs.smartrecruiters.com/Acme/{i}-x", "jobAd": {"sections": {
            "jobDescription": {"title": "The job", "text": "<p>Build and run things for customers.</p>"}}}})

    real = httpx.Client
    monkeypatch.setattr(board_sync.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(board_sync, "all_boards", lambda: [("smartrecruiters", "Acme")])
    return calls


def test_saves_every_place_but_not_old_or_survey_adverts(web):
    assert board_sync.run()["added"] == 2
    with session_scope() as s:
        rows = {j.title: j for j in s.scalars(select(Job))}
        assert set(rows) == {"Java Developer", "Finance Manager"}
        assert rows["Finance Manager"].location == "Lagos, Nigeria"
        assert rows["Finance Manager"].market == "other"  # an office in Lagos is not a worldwide job
        assert "Build and run things" in rows["Java Developer"].raw_text
        assert not rows["Java Developer"].is_hidden
        # saved quietly: nobody is alerted and no search engine is pinged
        assert s.scalar(select(func.count()).select_from(Task)) == 0


def test_second_run_renews_without_reading_descriptions_again(web):
    board_sync.run()
    with session_scope() as s:
        for j in s.scalars(select(Job)):
            j.open_until = NOW - timedelta(days=1)
    web.clear()
    res = board_sync.run()
    assert (res["added"], res["renewed"]) == (0, 2)
    assert web == ["/v1/companies/Acme/postings"]
    with session_scope() as s:
        assert all(j.open_until > NOW for j in s.scalars(select(Job)))


def test_office_job_stays_listed_while_the_employer_lists_it(web, client):
    board_sync.run()
    assert "Finance Manager" in client.get("/jobs").text  # posted 60 days ago, still on the career page
    with session_scope() as s:
        s.scalar(select(Job).where(Job.title == "Finance Manager")).open_until = NOW - timedelta(hours=1)
    assert "Finance Manager" not in client.get("/jobs?q=finance").text


def test_recruitee_offer():
    def answer(req):
        return httpx.Response(200, json={"offers": [{"title": "Engineer", "company_name": "Beta", "city": "Utrecht", "country": "Netherlands",
                                                     "careers_url": "https://beta.recruitee.com/o/engineer", "description": "<p>Hi</p>",
                                                     "requirements": "<p>Two years</p>", "published_at": "2026-12-20 10:00:00 UTC"}]})
    job, = boards.recruitee("beta", httpx.Client(transport=httpx.MockTransport(answer)))
    assert (job["company"], job["location"], job["posted_at"].day) == ("Beta", "Utrecht, Netherlands", 20)


def test_boards_file_has_no_repeats_and_loads():
    more = boards.load_boards(boards.MORE_FILE)
    assert len(more) > 1000 and len(more) == len(set(more))
    assert not set(more) & set(boards.load_boards() + boards.load_boards(boards.REMOTE_FILE))


@pytest.mark.parametrize("title", ["Delivery Driver", "Cashier", "Verkäufer (m/w/d)", "Employé Commercial H/F", "Warehouse Associate",
                                   "Assistant Manager", "Barista - Part Time", "Personal Trainer", "Care Assistant", "CNA (Certified Nurse Aide)", "Nursing Assistant"])
def test_low_paid_work_is_left_out(title):
    assert not board_sync.wanted(title, "")


@pytest.mark.parametrize("title", ["Senior Software Engineer", "Delivery Manager", "Retail Data Analyst", "Regional Information Security Officer",
                                   "Assistant Manager, Public Affairs", "Backend Programmer, Dedicated Server", "Account Executive",
                                   "SAP Extended Warehouse Management SME", "Investment Banking Associate", "Registered Nurse (RN)", "Nursing Manager", "Product Marketing Manager"])
def test_good_jobs_are_kept(title):
    assert board_sync.wanted(title, "")


def test_oracle_site_is_read_whole_then_only_renewed(monkeypatch):
    day = _ago(3)[:10]
    calls = []

    def answer(req):
        calls.append(req.url.path.rsplit("/", 1)[-1])
        if "Details" in req.url.path:
            return httpx.Response(200, json={"items": [{"ExternalDescriptionStr": "<p>Run the ledger.</p>", "WorkplaceTypeCode": "ORA_REMOTE",
                                                        "InternalResponsibilitiesStr": "staff only", "ExternalPostedStartDate": _ago(3)}]})
        return httpx.Response(200, json={"items": [{"TotalJobsCount": 2, "requisitionList": [
            {"Id": "77", "Title": "Finance Manager", "PostedDate": day, "PrimaryLocation": "PUNE, India",
             "secondaryLocations": [{"Name": "Delhi, India"}]},
            {"Id": "78", "Title": "Cashier", "PostedDate": day, "PrimaryLocation": "PUNE, India"}]}]})

    real = httpx.Client
    name = "abcd.fa.us2.oraclecloud.com/CX_1"
    monkeypatch.setattr(board_sync.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(board_sync, "all_boards", lambda: [("oracle", name)])
    monkeypatch.setitem(boards.NAMES, ("oracle", name), "Acme Bank")
    assert board_sync.run()["added"] == 1
    with session_scope() as s:
        j = s.scalars(select(Job)).one()
        assert (j.title, j.company, j.remote) == ("Finance Manager", "Acme Bank", True)
        assert j.post_url == "https://abcd.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/77"
        assert "Run the ledger" in j.raw_text and "staff only" not in j.raw_text and "Delhi" in j.location
    calls.clear()
    res = board_sync.run()
    assert (res["added"], res["renewed"]) == (0, 1) and calls == ["recruitingCEJobRequisitions"]


def test_workable_job_in_two_cities_is_one_job():
    row = {"title": "Data Engineer", "url": "https://apply.workable.com/j/ABC", "city": "Sofia", "country": "Bulgaria",
           "telecommuting": True, "published_on": "2026-12-20", "description": "<p>Pipelines</p>"}
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"name": "Beta", "jobs": [row, {**row, "city": "Varna"}]})))
    job, = boards.workable("beta", http)
    assert (job["company"], job["location"]) == ("Beta", "Sofia, Bulgaria (remote)")


def test_map_coordinates_are_cut_from_a_place():
    assert boards._raw("greenhouse", "A", "Nurse", "Pittsboro, NC 27312 | 35.756142911 | -79.177", "u", "", None)["location"] == "Pittsboro, NC 27312"

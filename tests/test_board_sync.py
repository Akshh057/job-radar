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


def _breezy(no, title, country, remote=True, how="remote", city=""):
    p = {"country": {"id": country[0], "name": country[1]}, "is_remote": remote, "remote_details": {"value": how}, "city": city}
    return {"id": f"{no:012x}", "name": title, "url": f"https://acme.breezy.hr/p/{no:012x}-x", "published_date": _ago(2),
            "location": p, "locations": [p], "company": {"name": "Acme"}, "salary": ""}


def test_breezy_jobs_are_open_worldwide_only_when_the_employer_picked_it(monkeypatch):
    rows = [_breezy(1, "Virtual Assistant", ("worldwide", "Worldwide")), _breezy(2, "Bookkeeper", ("US", "United States")),
            _breezy(3, "Recruiter", ("PH", "Philippines"), how="remote-location", city="Manila"),
            _breezy(4, "Office Manager", ("NG", "Nigeria"), how="hybrid"), _breezy(5, "Accountant", ("PK", "Pakistan"), remote=False, how=None)]
    asked = []

    def answer(req):
        asked.append(req.url.path)
        if req.url.path == "/json":
            return httpx.Response(200, json=rows)
        return httpx.Response(200, text='<div class="description"><p>Help our clients every day.</p></div><form>Apply</form>')

    real = httpx.Client
    monkeypatch.setattr(board_sync.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(board_sync, "all_boards", lambda: [("breezy", "acme")])
    monkeypatch.setitem(board_sync.LANES, "breezy", (2, 1000))
    assert board_sync.run()["added"] == 5
    with session_scope() as s:
        got = {j.title: (j.remote, list(j.open_to)) for j in s.scalars(select(Job))}
        assert "Help our clients" in s.scalars(select(Job)).first().raw_text
    assert got["Virtual Assistant"] == (True, ["*"]) and got["Bookkeeper"] == (True, ["us"]) and got["Recruiter"] == (True, ["ph"])
    assert got["Office Manager"][1] == [] and got["Accountant"] == (False, [])
    asked.clear()
    assert board_sync.run()["renewed"] == 5 and asked == ["/json"]


def test_a_system_that_says_slow_down_is_waited_for_then_left_alone(monkeypatch):
    waits, asked = [], []
    monkeypatch.setattr(board_sync._Pace, "hold", lambda self, s: waits.append(s))
    monkeypatch.setattr(board_sync, "LANES", {"greenhouse": (1, 1000), "lever": (1, 1000)})
    state = {"left": 2}

    def answer(req):
        name = req.url.path.split("/")[3]
        asked.append(name)
        if name == "patient" and not state["left"]:
            return httpx.Response(200, json={"jobs": [{"title": "Accountant", "location": {"name": "Lagos, Nigeria"}, "company_name": "Patient",
                                                        "absolute_url": "https://job-boards.greenhouse.io/patient/jobs/1", "content": "x", "updated_at": _ago(1)}]})
        state["left"] = max(0, state["left"] - 1) if name == "patient" else 0
        return httpx.Response(429, headers={"retry-after": "0"})

    real = httpx.Client
    monkeypatch.setattr(board_sync.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(board_sync, "all_boards", lambda: [("greenhouse", "patient"), ("greenhouse", "closed"), ("greenhouse", "never")])
    res = board_sync.run()
    assert res["added"] == 1 and waits[:2] == [30, 60] and asked.count("patient") == 3
    assert asked.count("closed") == board_sync.TRIES and "never" not in asked


def _feed_job(no, title, country, date, remote="false", company="Beta &amp; Co"):
    def tag(k, v):
        return f"<{k}>\n      <![CDATA[{v}]]>\n    </{k}>"
    return "<job>" + "".join(tag(k, v) for k, v in {
        "title": title, "date": date, "url": f"https://apply.workable.com/j/{no}", "company": company, "city": "", "state": "",
        "country": country, "remote": remote, "description": "<p>Plan and run <b>budgets</b>.</p>"}.items()) + "</job>"


def test_workable_is_read_from_its_one_feed(monkeypatch, tmp_path):
    import gzip

    new, old = _rfc(2), _rfc(400)
    xml = "<source><publisher>Workable</publisher>" + "".join((
        _feed_job("A1", "Finance Manager", "PH", new, "true"), _feed_job("A2", "Data Engineer", "NG", new),
        _feed_job("A3", "Accountant", "IN", old), _feed_job("A4", "Cashier", "US", new),
        _feed_job("A5", "Data Analyst", "IN", "no date"))) + "</source>"
    asked = []

    def answer(req):
        asked.append((str(req.url), req.headers["accept-encoding"]))
        return httpx.Response(200, stream=httpx.ByteStream(gzip.compress(xml.encode())), headers={"content-encoding": "gzip"})

    real = httpx.Client
    monkeypatch.setattr(board_sync.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(board_sync, "WORKABLE_WAIT", tmp_path / "wait")
    assert [b for b in board_sync.all_boards() if b[0] == "workable"] == [("workable", board_sync.ALL)]
    assert board_sync.run(kind="workable")["added"] == 2
    assert asked == [(boards.WORKABLE_FEED, "gzip")]
    with session_scope() as s:
        rows = {j.title: j for j in s.scalars(select(Job))}
        assert set(rows) == {"Finance Manager", "Data Engineer"}
        assert rows["Finance Manager"].open_to == ["ph"] and rows["Finance Manager"].remote
        assert rows["Data Engineer"].location == "Nigeria" and not rows["Data Engineer"].remote
        assert rows["Finance Manager"].company == "Beta & Co" and "budgets" in rows["Finance Manager"].raw_text


def test_a_job_cut_in_two_by_the_download_is_still_one_job():
    x = _feed_job("B1", "Tax Manager", "KE", _rfc(1))
    assert [j["title"] for j in boards.workable_feed([x[:90], x[90:200], x[200:]], lambda t, p: True)] == ["Tax Manager"]


def _rfc(days):
    return (NOW - timedelta(days=days)).strftime("%a, %d %b %Y %H:%M:%S UTC")


def test_workable_refusal_is_remembered_and_a_cut_download_is_still_read(monkeypatch, tmp_path):
    import gzip
    import time

    monkeypatch.setattr(board_sync, "WORKABLE_WAIT", tmp_path / "wait")
    zipped = gzip.compress(("<source>" + _feed_job("C1", "Tax Manager", "KE", _rfc(1)) + "x" * 5000).encode())
    asked = []

    class Cut(httpx.SyncByteStream):
        def __iter__(self):
            yield zipped[:-12]
            raise httpx.RemoteProtocolError("peer closed connection")

    def answer(req):
        asked.append(1)
        if len(asked) == 1:
            return httpx.Response(200, stream=Cut())
        return httpx.Response(429, headers={"retry-after": "86400"})

    real = httpx.Client
    monkeypatch.setattr(board_sync.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer)))
    assert board_sync.run(kind="workable")["added"] == 1
    assert board_sync.run(kind="workable")["failed"] == 1 and len(asked) == 2
    assert board_sync.run(kind="workable")["failed"] == 1 and len(asked) == 2  # told to wait a day: not asked again
    assert board_sync.WORKABLE_WAIT.stat().st_mtime > time.time() + 80_000
    copy = tmp_path / "copy.gz"
    copy.write_bytes(zipped)
    assert board_sync.run(kind="workable", feed=str(copy))["renewed"] == 1 and len(asked) == 2

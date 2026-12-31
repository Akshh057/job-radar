"""Link-following scrapers get a tiny answer; people, with or without cookies, can always go on."""

import pytest
from fastapi.testclient import TestClient

from tests.factories import make_job


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app(), follow_redirects=False)


INSIDE = {"sec-fetch-site": "same-origin", "user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/154.0.0.0 Safari/537.36"}


def _job():
    return make_job(url="https://boards.greenhouse.io/zed/jobs/9", title="Data Analyst", company="Zed", role_category="data",
                    is_hidden=False, direct_email="", source="greenhouse")


def test_no_cookie_from_inside_the_site_gets_a_small_page_with_a_way_on(client):
    j = _job()
    r = client.get(f"/jobs/{j}/go", headers=INSIDE)
    assert r.status_code == 403 and f"href='/jobs/{j}'" in r.text and len(r.text) < 600
    r = client.get(f"/app/jobs/{j}/tailor", headers=INSIDE)
    assert r.status_code == 403 and f"href='/login?next=/jobs/{j}'" in r.text


def test_someone_who_saw_the_job_page_goes_straight_on(client):
    j = _job()
    assert client.get(f"/jobs/{j}", headers=INSIDE).status_code == 200  # sets the cookie
    r = client.get(f"/jobs/{j}/go", headers=INSIDE)
    assert r.status_code == 303 and r.headers["location"] == "https://boards.greenhouse.io/zed/jobs/9"
    assert client.get(f"/app/jobs/{j}/tailor", headers=INSIDE).status_code == 303


def test_a_shared_link_and_ordinary_pages_are_untouched(client):
    j = _job()
    assert client.get(f"/jobs/{j}/go", headers={**INSIDE, "sec-fetch-site": "cross-site"}).status_code == 303
    assert client.get(f"/jobs/{j}", headers=INSIDE).status_code == 200
    assert client.get("/login", headers=INSIDE).status_code == 200

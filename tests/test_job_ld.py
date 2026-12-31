"""Google Jobs structured data: every posting must name a place or applicant countries."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as J

from sonar.web import job_ld
from sonar.web.routes_public import _job_location_ld
from tests.test_web import client, make_job  # noqa: F401


def ld(**kw):
    job = J(**{"cities": [], "market": "", "remote": False, **kw})
    return _job_location_ld(job, {})


def test_remote_global_and_europe_get_applicant_countries():
    for market in ("global", "europe", "india", "us"):
        out = ld(market=market, remote=True)
        assert out["jobLocationType"] == "TELECOMMUTE"
        assert out["applicantLocationRequirements"]


def test_onsite_without_city_falls_back_to_country():
    assert ld(market="india")["jobLocation"][0]["address"]["addressCountry"] == "IN"


def test_city_gets_country_and_unplaceable_job_gets_no_markup():
    assert ld(market="europe", cities=["Berlin"])["jobLocation"][0]["address"]["addressCountry"] == "DE"
    assert ld(market="europe") is None
    assert ld(market="global") is None


NOW = datetime(2026, 12, 31, tzinfo=timezone.utc)


def test_a_place_outside_our_city_list_is_read_from_the_location():
    def at(location, market="other"):
        return [p["address"] for p in job_ld.places(location, market)]

    assert at("Riverside, CA, United States", "us") == [{"@type": "PostalAddress", "addressCountry": "US", "addressLocality": "Riverside", "addressRegion": "CA"}]
    assert at("Edgewater, MD")[0]["addressCountry"] == "US" and at("Winnipeg, MB")[0]["addressCountry"] == "CA"
    assert at("Budapest, , Hungary") == [{"@type": "PostalAddress", "addressCountry": "HU", "addressLocality": "Budapest"}]
    assert at("Melbourne")[0]["addressCountry"] == "AU" and at("Japan") == [{"@type": "PostalAddress", "addressCountry": "JP"}]
    assert at("Tbilisi, Georgia")[0]["addressCountry"] == "GE" and at("Atlanta, Georgia", "us")[0]["addressCountry"] == "US"
    assert [a["addressLocality"] for a in at("Midrand, Gauteng, South Africa; Durban, KZN, South Africa")] == ["Midrand", "Durban"]
    assert at("Bengaluru, IN", "india")[0]["addressCountry"] == "IN" and at("Berlin, DE") == [] and at("Gary, IN", "us")[0]["addressCountry"] == "US"
    assert at("Livingston Road") == at("") == at("Remote") == []  # never a guess
    assert "addressLocality" not in at("bundesweit, , Germany", "europe")[0]


def test_onsite_job_in_another_country_gets_markup():
    assert ld(market="other", location="Dhaka, Dhaka Division, Bangladesh")["jobLocation"][0]["address"]["addressCountry"] == "BD"
    assert ld(market="europe", location="Nantes, Pays de la Loire, France")["jobLocation"][0]["address"]["addressLocality"] == "Nantes"


def test_a_remote_job_names_the_countries_it_is_really_open_to():
    def who(**kw):
        return [c["name"] for c in ld(remote=True, **kw)["applicantLocationRequirements"]]

    assert who(market="other", open_to=["ph", "ae"]) == ["Philippines", "United Arab Emirates"]
    assert {"Nigeria", "India", "United States"} <= set(who(market="global", open_to=["*"]))
    assert "jobLocation" not in ld(remote=True, market="us", cities=["New York"], open_to=["us"])


def test_an_open_job_is_never_marked_expired():
    def until(**kw):
        return job_ld.valid_through(J(**{"posted_at": NOW - timedelta(days=60), "open_until": None, "source": "greenhouse", **kw}), NOW)

    assert until(open_until=NOW + timedelta(days=3)) is None  # still on the employer's page
    assert until(open_until=NOW - timedelta(days=1)) == NOW - timedelta(days=1)  # taken down
    assert until(source="himalayas", open_until=NOW + timedelta(days=20)) == NOW + timedelta(days=20)  # a real end date
    assert until(source="linkedin", posted_at=NOW) == NOW + timedelta(days=30)


def test_google_gets_the_whole_description_escaped():
    assert job_ld.full_text("Build <APIs>\n- Python\n- SQL\nApply now") == "<p>Build &lt;APIs&gt;</p><ul><li>Python</li><li>SQL</li></ul><p>Apply now</p>"


def test_hiring_posts_have_a_sitemap_of_their_own(client):
    post = make_job(url="https://linkedin.com/posts/one", source="linkedin")
    page = make_job(url="https://boards.greenhouse.io/x/1", source="greenhouse")
    got = client.get("/sitemap-posts.xml").text
    assert f"/jobs/{post}/" in got and f"/jobs/{page}/" not in got and "/sitemap-posts.xml" in client.get("/robots.txt").text


def test_googles_daily_calls_go_to_hiring_posts_and_india_first(client, monkeypatch):
    from sonar.services import google_indexing as g

    post = J(source="linkedin", company="Acme", rank=5, is_repeat=False, market="india")
    assert not g.for_google(post)  # no key, no calls
    monkeypatch.setattr(g, "_load_sa", lambda: {"client_email": "x"})
    monkeypatch.setattr(g, "PER_DAY", 3)
    monkeypatch.setattr(g, "ABROAD_PER_DAY", 1)
    assert not g.for_google(J(**{**vars(post), "source": "himalayas"})) and not g.for_google(J(**{**vars(post), "company": ""}))
    abroad = J(**{**vars(post), "market": "us"})
    assert g.for_google(abroad) and not g.for_google(abroad)
    assert [g.for_google(post) for _ in range(3)] == [True, True, False]

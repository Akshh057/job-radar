"""Remote jobs by where the person lives: who may apply, and the pages built on it."""

import re
import pytest

from sonar import eligibility, quality
from sonar.db import session_scope
from sonar.models import Job
from tests.factories import make_job
from tests.test_web import client  # noqa: F401  (fixture)

_seq = iter(range(10**6))


def _where(location="Remote", source="himalayas", title="Virtual Assistant", text="We hire great people.", **kw):
    return eligibility.open_to(remote=True, location=location, source=source, title=title, text=text, **kw)


@pytest.mark.parametrize("location,codes", [
    ("Philippines (Remote)", ["ph"]), ("Brazil (Remote)", ["br"]), ("South Africa (Remote)", ["za"]),
    ("Canada, United States (Remote)", ["ca", "us"]), ("USA Only (Remote)", ["us"]), ("UK (Remote)", ["gb"]),
    ("Remote", ["*"]), ("Remote (Worldwide)", ["*"]), ("Berlin (Remote)", ["de"]), ("Lagos (Remote)", ["ng"]),
    ("Atlantis (Remote)", []), ("Americas (Remote)", sorted((*eligibility.LATAM, "us", "ca"))),
])
def test_countries_come_from_the_location(location, codes):
    assert _where(location) == codes


def test_regions_cover_their_countries():
    assert {"br", "mx", "ar"} <= set(_where("LATAM (Remote)")) and "ph" not in _where("LATAM (Remote)")
    assert {"ng", "ke", "ae", "de"} <= set(_where("EMEA (Remote)")) and "in" not in _where("EMEA (Remote)")
    assert {"ph", "in", "id"} <= set(_where("APAC (Remote)"))
    assert "ng" not in _where("South Africa (Remote)")  # not read as the region "Africa"


def test_a_bare_remote_label_proves_nothing_on_boards_that_do_not_list_limits():
    for source in ("wwr", "linkedin", "arbeitnow", "greenhouse", "remoteok"):
        assert _where(source=source) == [], source
    assert _where(source="wwr", text="This is a remote, worldwide role.") == ["*"]
    assert _where(source="wwr", text="Trusted by 20,000 customers worldwide.") == []


@pytest.mark.parametrize("text", [
    "Candidates must be located in the United States.", "You must be authorized to work in the US.",
    "This position is remote and based in the United States", "US based applicants only",
    "Open to Filipino candidates based in the Philippines only", "Benefits: 401(k) and dental.",
    "- Based in: Poland, Spain, Czech Republic", "Active security clearance needed.", "You are licensed in Texas.",
])
def test_a_limit_in_the_post_beats_the_worldwide_label(text):
    for got in (_where(text=text), _where("Remote (Worldwide)", source="linkedin", text=text)):
        assert "*" not in got and "ng" not in got


def test_the_title_knows_better_than_the_label():
    assert _where(title="Junior Software Engineer (Argentina)") == ["ar"]
    assert _where(title="Regional Sales Manager, NYC") == ["us"]
    assert "ng" in _where(title="Sales Lead, EMEA")
    assert _where(title="Join us as a Virtual Assistant") == ["*"]  # "us" the word, not the country


def test_not_remote_hybrid_and_other_languages():
    assert eligibility.open_to(remote=False, location="Remote") == []
    assert _where("Philippines (Hybrid, Remote)") == []
    assert _where(text="Estamos procurando uma pessoa para trabalhar com nossa equipe de dados e projetos. " * 8) == []
    assert _where("Bengaluru (Remote)", source="linkedin", market="india") == ["in"]


def test_title_words_match_the_same_in_python_and_postgres(client):
    from sqlalchemy import literal, select

    titles = ["Virtual Assistant", "Executive VA (Part-time)", "Senior Vault Engineer", "Customer Service Rep", "AI Trainer - Hindi",
              "Copywriter", "UX Writer", "Backend Engineer (Node.js)", ".NET Developer", "HR Manager", "Chrome Lead", "QA Engineer",
              "Sales/Marketing Executive", "Data Entry Clerk", "MLOps Engineer", "Search Quality Rater", "Ghostwriter"]
    with session_scope() as s:
        for t in titles:
            found = [k for k in eligibility.TITLES if s.scalar(select(literal(t).op("~*")(eligibility.title_sql(k))))]
            assert tuple(found) == eligibility.title_kinds(t), t
    assert "virtual-assistant" not in eligibility.title_kinds("Senior Vault Engineer")
    assert "recruiter" not in eligibility.title_kinds("Chrome Lead")


def test_saving_and_reworking_a_job_fills_who_may_apply():
    row = quality.for_dict({"title": "Virtual Assistant", "company": "Acme", "raw_text": "Help our team.", "remote": True,
                            "location": "Philippines (Remote)", "source": "himalayas", "is_hidden": False, "market": "other"})
    assert row["open_to"] == ["ph"]
    # A feed's whole list beats the three names its location shows, and survives a later rework.
    full = eligibility.from_names(["Albania", "Algeria", "Angola", "Kenya", "Nigeria"])
    jid = make_job(url="https://example.com/full", title="Writer", remote=True, source="himalayas", market="global",
                   location="Albania, Algeria, Angola +2 more (Remote)", open_to=full, cities=[], raw_text="Write for us.")
    with session_scope() as s:
        quality.apply(s.get(Job, jid))
    with session_scope() as s:
        assert set(s.get(Job, jid).open_to) == {"al", "dz", "ao", "ke", "ng"}


def _jobs(n, open_to, title="Virtual Assistant", **kw):
    for i in range(n):
        make_job(url=f"https://example.com/rc-{next(_seq)}", title=title, company=f"Co {next(_seq)}", remote=True, open_to=open_to,
                 cities=[], location=kw.get("location", "Remote"), market=kw.get("market", "global"), role_category=kw.get("role", "operations"),
                 source="himalayas", direct_email="")


def test_country_page_lists_only_jobs_people_there_may_apply_to(client):
    _jobs(4, ["*"])
    _jobs(3, ["ph"], location="Philippines (Remote)", market="other")
    _jobs(5, ["br"], location="Brazil (Remote)")
    _jobs(6, [], location="Remote")
    r = client.get("/remote-jobs-in/philippines/virtual-assistant")
    assert r.status_code == 200 and 'name="robots"' not in r.text
    assert "Remote virtual assistant jobs open to people in the Philippines" in r.text
    assert "HiringSonar lists 7 open remote virtual assistant jobs for people in the Philippines as of" in r.text
    assert r.text.index("HiringSonar lists 7 open") < r.text.index('class="feed"')  # the answer comes first
    assert "3 name the Philippines or its region, and 4 are open worldwide." in r.text
    assert "Brazil (Remote)" not in r.text
    assert "$5 for 7 days or $10 for 30 days" in r.text and "no automatic renewal" in r.text
    assert "₹99" in client.get("/remote-jobs-in/india").text
    assert "HiringSonar lists 4 open remote jobs for people anywhere in the world" in client.get("/remote-jobs-in/worldwide").text


def test_a_country_page_that_only_repeats_the_worldwide_list_is_not_indexed(client):
    _jobs(6, ["*"])
    r = client.get("/remote-jobs-in/ghana/virtual-assistant")
    assert r.status_code == 200 and "lists 6 open remote" in r.text
    assert '<meta name="robots" content="noindex,follow">' in r.text
    assert "ghana/virtual-assistant" not in client.get("/sitemap.xml").text
    assert 'name="robots"' not in client.get("/remote-jobs-in/worldwide/virtual-assistant").text


def test_a_full_shared_page_is_open_to_ai_search_but_kept_off_google(client):
    _jobs(15, ["*"])
    r = client.get("/remote-jobs-in/ghana/virtual-assistant").text
    assert '<meta name="googlebot" content="noindex,follow">' in r and 'name="robots"' not in r
    assert "ghana/virtual-assistant</loc>" in client.get("/sitemap.xml").text
    _jobs(1, ["gh"], location="Ghana (Remote)", market="other")
    from sonar.web import pagecache

    pagecache.clear()
    assert 'name="googlebot"' not in client.get("/remote-jobs-in/ghana/virtual-assistant").text


def test_ai_visits_are_logged_and_people_are_not(client, caplog):
    import logging

    logging.getLogger("sonar.web").disabled = False  # running the migrations in tests switches existing loggers off
    with caplog.at_level(logging.INFO, logger="sonar.web"):
        client.get("/remote-jobs-in/nigeria", headers={"user-agent": "Mozilla/5.0 (compatible; ChatGPT-User/1.0; +https://openai.com/bot)"})
        client.get("/remote-jobs-in/kenya", headers={"user-agent": "Mozilla/5.0 Chrome/140"})
    lines = [r.getMessage() for r in caplog.records if "aivisit" in r.getMessage()]
    assert len(lines) == 1 and lines[0].startswith("aivisit chatgpt-user 200 ") and lines[0].endswith("/remote-jobs-in/nigeria -")


def test_legit_page_says_what_it_costs_and_is_linked(client):
    r = client.get("/is-hiringsonar-legit")
    assert r.status_code == 200 and "Dodo Payments" in r.text and "Nothing renews" in r.text and "{" not in r.text.split("<article")[-1][:400]
    assert 'href="/is-hiringsonar-legit"' in client.get("/about").text and "/is-hiringsonar-legit" in client.get("/llms.txt").text
    assert "/is-hiringsonar-legit</loc>" in client.get("/sitemap.xml").text


def test_warming_opens_the_fullest_pages_and_stops_when_the_site_is_down(client, monkeypatch):
    import httpx

    from sonar.services import warm

    _jobs(5, ["*"])
    _jobs(4, ["ng"], location="Nigeria (Remote)", market="other")
    paths = warm.paths()
    assert paths[0].endswith(("/nigeria", "/nigeria/virtual-assistant", "/remote-jobs/operations")) and len(paths) == len(set(paths))
    opened = []
    monkeypatch.setattr(httpx.Client, "get", lambda self, url: opened.append(url) or httpx.Response(200))
    assert warm.run("http://127.0.0.1:1", pause=0) == len(opened) == len({*warm.hubs(), *paths})
    assert opened[0].endswith(":1/") and any(u.endswith("/reports/us-new-grad-hiring") for u in opened)

    def down(self, url):
        opened.append(url)
        raise httpx.ConnectError("no")

    opened.clear()
    waits = []
    monkeypatch.setattr(warm.time, "sleep", waits.append)
    monkeypatch.setattr(httpx.Client, "get", down)
    assert warm.run("http://127.0.0.1:1", pause=0) == 0 and len(opened) == warm.GIVE_UP and sum(waits) == 300  # then it stops


def test_country_pages_are_linked_listed_and_thin_ones_are_not(client):
    _jobs(5, ["*"])
    _jobs(1, ["ng"], location="Nigeria (Remote)", market="other")
    _jobs(2, ["*"], title="Graphic Designer", role="design")
    page = client.get("/remote-jobs-in/nigeria").text
    assert 'href="/remote-jobs-in/nigeria/virtual-assistant"' in page and 'href="/remote-jobs-in/kenya"' in page
    assert "/remote-jobs-in/nigeria/graphic-design" not in page
    assert '<meta name="robots" content="noindex,follow">' in client.get("/remote-jobs-in/nigeria/graphic-design").text
    for where in ("/browse", "/remote-jobs"):
        assert 'href="/remote-jobs-in/nigeria"' in client.get(where).text, where
    sitemap = client.get("/sitemap.xml").text
    assert "/remote-jobs-in/nigeria/virtual-assistant</loc>" in sitemap and "nigeria/graphic-design" not in sitemap
    jid = make_job(url="https://example.com/va", title="Virtual Assistant", remote=True, open_to=["*"], location="Remote",
                   cities=[], market="global", role_category="operations")
    assert 'href="/remote-jobs-in/worldwide/virtual-assistant"' in client.get(f"/jobs/{jid}").text


def test_short_addresses_lead_to_the_country_pages(client):
    for cc, place in (("NG", "nigeria"), ("US", "united-states"), ("XX", "worldwide")):  # /remote: the visitor's own list
        r = client.get("/remote", headers={"cf-ipcountry": cc}, follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"] == f"/remote-jobs-in/{place}" and "no-store" in r.headers["cache-control"]
    for word, place in (("nigeria", "nigeria"), ("south-africa", "south-africa")):
        r = client.get(f"/{word}?utm_source=x", follow_redirects=False)
        assert r.status_code == 301 and r.headers["location"] == f"/remote-jobs-in/{place}?utm_source=x"


def test_a_country_typed_any_way_opens_its_page(client):
    for word, place in (("India", "india"), ("INDIA", "india"), ("uk", "united-kingdom"), ("usa", "united-states"), ("US", "united-states"),
                        ("uae", "united-arab-emirates"), ("southafrica", "south-africa"), ("SouthAfrica", "south-africa"), ("SriLanka", "sri-lanka"),
                        ("sweden", "sweden"), ("iceland", "worldwide")):
        r = client.get(f"/{word}", follow_redirects=False)
        assert r.status_code == 301 and r.headers["location"] == f"/remote-jobs-in/{place}", word
    r = client.get("/yourcountry", headers={"cf-ipcountry": "KE"}, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/remote-jobs-in/kenya"
    for word in ("atlantis", "wp-admin", "indiana", "favicon.ico"):
        assert client.get(f"/{word}", follow_redirects=False).status_code != 301, word
    assert client.get("/pricing").status_code == 200 and client.get("/blog").status_code == 200 and client.get("/healthz").json() == {"ok": True}  # real pages win


def test_the_preview_card_never_names_the_crawlers_country(client):
    for word in ("remote", "yourcountry"):
        r = client.get(f"/{word}", headers={"cf-ipcountry": "US", "user-agent": "Twitterbot/1.0"}, follow_redirects=False)
        assert r.status_code == 200 and "people in your country" in r.text and "the US" not in r.text, word
        assert "summary_large_image" in r.text and "card-your-country.jpg" in r.text
        r = client.get(f"/{word}", headers={"cf-ipcountry": "US", "user-agent": "ChatGPT-User/1.0"}, follow_redirects=False)
        assert r.headers["location"] == "/remote-jobs-in/worldwide"
    assert client.get("/static/card-your-country.jpg").status_code == 200


def test_unknown_countries_and_titles_are_404(client):
    for path in ("/remote-jobs-in/atlantis", "/remote-jobs-in/nigeria/astronaut", "/remote-jobs-in/us"):
        assert client.get(path).status_code == 404, path


def test_india_remote_page_no_longer_counts_jobs_for_brazil_only(client):
    _jobs(3, ["br"], title="Backend Engineer", role="software", location="Brazil (Remote)")
    _jobs(3, ["*"], title="Backend Engineer", role="software")
    assert "HiringSonar lists 3 remote software jobs open to people in India" in client.get("/remote-jobs/software/india").text


def test_llms_txt_names_the_pages_and_alerts_follow_them(client):
    text = client.get("/llms.txt").text
    assert "/remote-jobs-in/philippines/virtual-assistant" in text and "south-africa" in text and "customer-support" in text
    from sonar.services import job_alerts

    w = job_alerts.watch("/remote-jobs-in/kenya/writer")
    assert w.path == "/remote-jobs-in/kenya/writer" and "Kenya" in w.label and w.filters["open_to"] == "kenya"
    assert job_alerts.watch("/remote-jobs-in/atlantis") is None and job_alerts.watch("/remote-jobs-in/kenya/astronaut") is None


def test_the_web_process_reads_the_workers_counts(client, tmp_path, monkeypatch):
    from sonar.settings import get_settings
    from sonar.web import routes_discover

    f = tmp_path / "counts.json"
    monkeypatch.setattr(get_settings(), "landing_counts_file", str(f))
    _jobs(5, ["*"])
    with session_scope() as s:
        assert routes_discover.counts(s)["/remote-jobs-in/worldwide"] == 5  # no file yet: it counts itself
    assert routes_discover.write_counts() > 0
    monkeypatch.setattr(routes_discover, "_build", lambda s: 1 / 0)
    routes_discover.clear_cache()
    with session_scope() as s:
        assert routes_discover.counts(s)["/remote-jobs-in/worldwide"] == 5


def _body_links(html):
    """Links in the body of a page: ChatGPT's crawler skips the footer."""
    return set(re.findall(r'href="(/remote-jobs-in/[^"?]+)', html.split('<footer class="f"')[0]))


def test_pages_ai_crawlers_read_link_to_country_pages_in_the_body(client):
    from sonar.web import pagecache, routes_discover

    _jobs(16, ["*"], title="Data Analyst", role="data")
    _jobs(16, ["*"], title="Entry Level Associate")
    _jobs(6, ["in"], title="Data Analyst", role="data", location="India (Remote)", market="india")
    office = make_job(url="https://example.com/near-1", title="Data Analyst", company="Near Co", remote=False, open_to=[], cities=["Pune"],
                      location="Pune", market="india", role_category="data", direct_email="")
    with session_scope() as s:
        assert set(eligibility.TITLES) >= {k for ks in routes_discover._ROLE_KINDS.values() for k in ks}
        assert set(routes_discover._ROLE_KINDS) >= set(routes_discover.ROLES)
        a, b = (routes_discover.near(s, home="india", seed=x)["links"] for x in ("one", "another"))
        assert len(a) == len(b) == 10 and a != b  # the last places move on from page to page
    routes_discover.clear_cache()
    pagecache.clear()
    assert {"/remote-jobs-in/india", "/remote-jobs-in/india/data-analyst"} <= _body_links(client.get(f"/jobs/{office}").text)
    assert {"/remote-jobs-in/india", "/remote-jobs-in/india/data-analyst", "/remote-jobs-in/worldwide"} <= _body_links(client.get("/hiring/near-co").text)
    for path in ("/off-campus-drives", "/fresher-jobs/pune", "/internships/pune", "/jobs-in/pune", "/jobs-in/pune/data", "/roles/data-jobs-in-pune"):
        r = client.get(path)
        assert r.status_code == 200 and len(_body_links(r.text)) >= 5, path


@pytest.mark.parametrize("text,codes", [
    ("Full-time and fully remote, open to candidates in Nigeria.", ["ng"]), ("Remote – Pakistan only", ["pk"]),
    ("Remote (Anywhere in Pakistan)", ["pk"]), ("Remote. Candidates must be based in the Philippines, Kenya, or South Africa.", ["ke", "ph", "za"]),
    ("Fully remote. Hiring Regions: Mexico, Egypt, Pakistan & India.", ["eg", "in", "mx", "pk"]), ("Location: Cebu, Philippines (remote)", ["ph"]),
    ("Remote. You don't have to be based in Pakistan.", []), ("Remote. We cannot accept applicants from Nigeria.", []),
    ("Headquarters: Remote, Ireland", []), ("Remote work. We help brands reach customers in Nigeria and Pakistan.", []),
    ("Remote. Applicants in the EU can read our privacy notice.", []), ("Remote team. Our offices are in Manila and Lagos.", []),
    ("Location: Industrial Park, Faisalabad, Pakistan", []), ("Location: Karachi, Pakistan. On-site, no remote work.", []),
])
def test_a_post_that_names_where_its_applicants_must_be(text, codes):
    assert _where("Remote / Flexible", source="linkedin", text=text) == codes


@pytest.mark.parametrize("text", [
    "You will talk to U.S.-based customers.", "Research U.S.-based small businesses.", "Hybrid cloud and DevOps.",
    "We hire without regard to religion, ethnicity, citizenship or disability.",
])
def test_words_that_only_look_like_a_limit(text):
    assert _where("Worldwide (remote)", source="breezy", text=text) == ["*"]


def test_a_part_of_a_continent_is_not_all_of_it():
    assert _where("Southeast Asia (Remote)") == ["id", "kh", "my", "ph", "sg", "th", "vn"]
    assert {"pk", "bd"} <= set(_where("South Asia (Remote)")) and "ph" not in _where("South Asia (Remote)")
    assert "ng" in _where("West Africa (Remote)") and "ke" not in _where("West Africa (Remote)")
    assert {"ng", "ke", "za"} <= set(_where("Africa (Remote)")) and {"pk", "ph"} <= set(_where("Asia (Remote)"))


@pytest.mark.parametrize("text,codes", [
    ("We welcome applicants from anywhere in the world, please disregard the listed countries.", ["*"]),
    ("We are remote and we hire worldwide.", ["*"]), ("You can be located anywhere in the world.", ["*"]),
    ("Remote, must be located in Nigeria or Kenya.", ["ke", "ng", "pl"]), ("Location: Remote (Pakistan, South Africa)", ["pk", "pl", "za"]),
    ("Perks: work from anywhere in the world.", ["pl"]), ("We can hire people in any country where we have a legal entity.", ["pl"]),
    ("Our mission is to transform hiring worldwide.", ["pl"]), ("We cannot take applicants from Nigeria.", ["pl"]),
    ("We hire worldwide. You must be authorized to work in Poland.", ["pl"]),
])
def test_a_post_may_open_a_job_beyond_its_office(text, codes):
    assert _where("Poland (remote)", source="workable", text=text) == codes


def test_a_feeds_own_country_list_is_not_widened_by_a_sentence():
    assert _where("Poland (Remote)", text="Remote, must be located in Nigeria.") == ["pl"]


def test_a_sales_region_in_a_title_is_not_who_may_apply():
    assert _where(source="greenhouse", title="Sales Engineer, EMEA") == []
    assert _where(source="greenhouse", title="AI Trainer - Philippines") == ["ph"]


def test_work_done_in_person_is_never_open_worldwide():
    assert _where("Worldwide (remote)", title="Attendance Officer") == [] == _where("Worldwide (remote)", title="Truck Driver")
    assert _where("Worldwide (remote)", title="SQL Server Developer") == ["*"] == _where("Worldwide (remote)", title="Driver Software Engineer")


def test_stored_jobs_are_read_again_after_a_new_rule(client):
    make_job(url="https://x.co/a", title="Writer", remote=True, open_to=[], location="Remote", market="other", source="ashby",
             raw_text="Fully remote, open to candidates in Nigeria.")
    make_job(url="https://x.co/b", title="Writer", remote=True, open_to=[], location="Remote", market="other", source="ashby")
    with session_scope() as s:
        assert quality.place_remote(s) == {"read": 2, "placed": 1}
    with session_scope() as s:
        assert sorted(map(list, (j.open_to for j in s.query(Job)))) == [[], ["ng"]]


def test_a_wrong_yes_is_taken_back_when_stored_jobs_are_read_again(client):
    make_job(url="https://x.co/a", title="Writer", remote=True, open_to=["id", "pk"], location="Southeast Asia (Remote)", market="other", source="ashby")
    make_job(url="https://x.co/b", title="Writer", remote=True, open_to=["pl"], location="Poland (Remote)", market="other", source="himalayas",
             raw_text="We welcome applicants from anywhere in the world.")
    with session_scope() as s:
        quality.place_remote(s)
    with session_scope() as s:
        got = {j.post_url[-1]: list(j.open_to) for j in s.query(Job)}
    assert "pk" not in got["a"] and "ph" in got["a"] and got["b"] == ["*"]

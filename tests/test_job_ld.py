"""Google Jobs structured data: every posting must name a place or applicant countries."""
from types import SimpleNamespace as J

from sonar.web.routes_public import _job_location_ld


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

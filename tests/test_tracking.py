"""Analytics bot filtering and first-touch signup attribution (ref, utm_source, Referer)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from sonar.settings import get_settings


def test_analytics_snippet_filters_bots_and_defers_load(monkeypatch):
    monkeypatch.setenv("POSTHOG_KEY", "phc_test_key")
    get_settings.cache_clear()
    try:
        from sonar.web.app import create_app

        html = TestClient(create_app()).get("/").text
        assert "nav.webdriver" in html
        assert "meta-webindexer" in html
        assert "bytespider" in html
        assert "isTrusted === false" in html
        assert "pointermove" in html
        assert "touchstart" in html
        assert "setTimeout(load, 1500)" not in html
    finally:
        get_settings.cache_clear()


def test_first_touch_attribution_captures_utm_and_external_referer():
    from sonar.web.app import create_app

    app = create_app()
    # 1. utm_source + utm_campaign
    c1 = TestClient(app)
    r1 = c1.get("/pricing?utm_source=instagram&utm_campaign=reel1")
    assert r1.status_code == 200
    assert "hs_session" in c1.cookies

    # 2. external Referer header
    c2 = TestClient(app)
    r2 = c2.get("/pricing", headers={"referer": "https://chatgpt.com/c/123"})
    assert r2.status_code == 200
    assert "hs_session" in c2.cookies

    # 3. same-origin Referer should NOT set a tracking session cookie
    c3 = TestClient(app)
    r3 = c3.get("/pricing", headers={"referer": "http://testserver/"})
    assert r3.status_code == 200
    assert "hs_session" not in c3.cookies

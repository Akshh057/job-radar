"""Keep the country and job title pages ready, so the first visit isn't the slow one.

ChatGPT opens a page the moment someone asks a question and gives up on slow ones. Building a list takes
a second or more; a stored copy takes a few milliseconds. The worker asks the web process for each page in
turn every few hours, before its stored copy (sonar.web.pagecache, 6 hours) runs out.
"""

from __future__ import annotations

import logging
import threading
import time
from urllib.parse import urlsplit

import httpx

from sonar.settings import get_settings

log = logging.getLogger("sonar.warm")
EVERY = 2.5 * 3600
PAUSE = 0.7  # between pages: about 3,700 of them in an hour, leaving the server free for people and crawlers
GIVE_UP, WAIT = 20, 15  # five minutes of no answer
_busy = threading.Lock()
_counting = threading.Lock()


# Pages many others link to that are slow to build and aren't in the landing page counts.
HUBS = ("/", "/jobs", "/remote-jobs", "/browse", "/hiring", "/funded-startups", "/hidden-jobs", "/us-hidden-jobs", "/new-grad-jobs",
        "/fresher-jobs", "/remote-internships", "/off-campus-drives", "/visa-sponsorship-jobs", "/h1b-sponsors",
        "/reports/us-new-grad-hiring", "/reports/us-new-grad-hiring.json", "/reports/fresher-hiring", "/reports/fresher-hiring.json")


def hubs() -> list[str]:
    from sonar.markets import INDIAN_CITIES, US_CITIES
    from sonar.web.deps import slugify

    return [*HUBS, *(f"/{p}/{slugify(c)}" for p in ("fresher-jobs", "internships", "reports/fresher-hiring") for c in sorted(INDIAN_CITIES)),
            *(f"/{p}/{slugify(c)}" for p in ("new-grad-jobs", "reports/us-new-grad-hiring") for c in sorted(US_CITIES))]


def paths() -> list[str]:
    from sonar.db import session_scope
    from sonar.web import routes_discover

    with session_scope() as s:
        found = routes_discover.counts(s)
    # The fullest pages first: they are the ones most likely to be asked for.
    return sorted((p for p, n in found.items() if n >= routes_discover._enough(p)), key=lambda p: -found[p])


def run(base: str, pause: float = PAUSE) -> int:
    """Open every landing page once. Returns how many answered."""
    st = get_settings()
    site = urlsplit(st.base_url)
    headers = {"user-agent": "hiringsonar-page-cache", "host": site.netloc, "x-forwarded-proto": site.scheme}
    ok = failed = 0
    with httpx.Client(timeout=30, headers=headers) as c:
        for p in dict.fromkeys([*hubs(), *paths()]):
            # A deploy restarts this and the web process together, so the first pages often meet a site that isn't up,
            # or is turning visits away (503). Wait for it and ask again: these pages come first because they are slow.
            while failed < GIVE_UP:
                try:
                    code = c.get(base.rstrip("/") + p).status_code
                except httpx.ReadTimeout:
                    code = 0  # one page that is too slow: go on to the next
                except httpx.HTTPError:
                    code = 503
                if code != 503:
                    ok += code == 200
                    failed = 0
                    break
                failed += 1
                time.sleep(WAIT)
            if failed >= GIVE_UP:
                log.warning("stopped warming pages: the web process isn't answering")
                break
            time.sleep(pause)
    log.info("warmed %s pages", ok)
    return ok


def count() -> None:
    """Count the landing pages for the web process, in the background."""
    if not get_settings().landing_counts_file or not _counting.acquire(blocking=False):
        return

    def work():
        from sonar.web import routes_discover

        try:
            routes_discover.write_counts()
        except Exception:
            log.exception("could not count landing pages")
        finally:
            _counting.release()

    threading.Thread(target=work, daemon=True).start()


def start() -> None:
    """Warm in the background, one run at a time. Off unless WARM_PAGES_URL is set."""
    base = get_settings().warm_pages_url
    if not base or not _busy.acquire(blocking=False):
        return

    def work():
        try:
            run(base)
        except Exception:
            log.exception("could not warm pages")
        finally:
            _busy.release()

    threading.Thread(target=work, daemon=True).start()

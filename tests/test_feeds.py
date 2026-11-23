"""Unit tests for public job-board feeds (YC, HN Jobs, Remotive, RemoteOK, Himalayas, Arbeitnow, Jobicy, WWR)."""

from __future__ import annotations

import html
import json
from datetime import datetime, timezone

from sonar import ai
from sonar.ingest import build_job
from sonar.sources import feeds


class FakeResp:
    def __init__(self, payload):
        self._payload = payload
        self.text = payload if isinstance(payload, str) else json.dumps(payload)

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload if not isinstance(self._payload, str) else json.loads(self._payload)


class FakeClient:
    def __init__(self, responses: dict[str, object]):
        self.responses = responses

    def get(self, url, params=None):
        key = url
        if params and "offset" in params:
            key = f"{url}?offset={params['offset']}"
        return FakeResp(self.responses[key])


def test_yc_jobs_parses_salary_skills_and_skips_ai(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("structured YC feed must not call AI")

    monkeypatch.setattr(ai, "extract_job", boom)
    now_iso = datetime.now(timezone.utc).isoformat()
    page = {
        "props": {
            "jobPostings": [
                {
                    "id": 101,
                    "title": "Founding Backend Engineer",
                    "url": "/companies/acme/jobs/101-backend",
                    "location": "San Francisco, CA / Remote",
                    "type": "Full-time",
                    "salaryRange": "$150K - $200K",
                    "equityRange": "0.5% - 1.5%",
                    "minExperience": "3+ years",
                    "skills": ["Python", "PostgreSQL"],
                    "companyName": "Acme AI",
                    "companyBatchName": "W25",
                    "companyOneLiner": "AI copilot for logistics",
                    "hiringManager": {"fullName": "Jane Doe"},
                    "createdAt": now_iso,
                },
                {
                    "id": 102,
                    "title": "Software Intern",
                    "url": "/companies/indie/jobs/102-intern",
                    "location": "Bengaluru, India",
                    "type": "Internship",
                    "salaryRange": "₹50K/mo",
                    "minExperience": "Any (new grads ok)",
                    "skills": ["React"],
                    "companyName": "IndiePay",
                    "companyBatchName": "S24",
                    "createdAt": now_iso,
                },
                {
                    "id": 103,
                    "title": "Ops Lead",
                    "url": "/companies/other/jobs/103",
                    "location": "Dubai, UAE",
                    "type": "Full-time",
                    "companyName": "DesertCo",
                    "createdAt": now_iso,
                },
            ]
        }
    }
    raw_html = f'<div id="app" data-page="{html.escape(json.dumps(page), quote=True)}"></div>'
    posts = feeds.yc_jobs(FakeClient({"https://www.ycombinator.com/jobs": raw_html}), paths=["/jobs"])
    assert len(posts) == 2

    us = build_job(posts[0], 21.0)
    assert us["source"] == "yc" and us["market"] == "us" and us["remote"] is True
    assert us["cities"] == ["San Francisco"] and us["min_years"] == 3 and us["level"] == "experienced"
    assert "$150K - $200K" in us["salary_range"] and "python" in us["skills"]

    india = build_job(posts[1], 21.0)
    assert india["market"] == "india" and india["job_type"] == "internship" and india["level"] == "intern"
    assert india["cities"] == ["Bengaluru"]


def test_hn_job_stories_remotive_remoteok_himalayas_arbeitnow_jobicy_wwr():
    now_ts = int(datetime.now(timezone.utc).timestamp())
    now_iso = datetime.now(timezone.utc).isoformat()
    rfc_now = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")

    client = FakeClient({
        "https://hacker-news.firebaseio.com/v0/jobstories.json": [9001],
        "https://hacker-news.firebaseio.com/v0/item/9001.json": {
            "id": 9001, "by": "founder", "time": now_ts,
            "title": "Vercel (YC W20) Is Hiring a Systems Engineer (Remote)",
            "url": "https://vercel.com/careers/systems",
        },
        "https://remotive.com/api/remote-jobs": {"jobs": [{
            "url": "https://remotive.com/remote-jobs/dev/1", "title": "Staff Python Engineer",
            "company_name": "RemoteCo", "candidate_required_location": "Worldwide",
            "salary": "$140k", "tags": ["python", "aws"], "job_type": "full_time",
            "publication_date": now_iso, "description": "<p>Build APIs.</p>",
        }]},
        "https://remoteok.com/api": [
            {"legal": "notice"},
            {"position": "Frontend Engineer", "company": "Linear", "url": "https://remoteok.com/l/1",
             "location": "US Only", "epoch": now_ts, "salary_min": 130000, "salary_max": 170000,
             "tags": ["react", "typescript"], "description": "<p>React UI.</p>"},
        ],
        "https://himalayas.app/jobs/api?offset=0": {"jobs": [{
            "title": "ML Engineer", "companyName": "OpenAI", "guid": "https://himalayas.app/jobs/1",
            "locationRestrictions": ["United States"], "minSalary": 180000, "maxSalary": 220000,
            "currency": "USD", "employmentType": "Full Time", "categories": ["ai", "python"],
            "excerpt": "Train models", "pubDate": now_ts,
        }]},
        "https://himalayas.app/jobs/api?offset=20": {"jobs": []},
        "https://www.arbeitnow.com/api/job-board-api": {"data": [{
            "title": "Backend Engineer", "company_name": "N26", "url": "https://arbeitnow.com/jobs/1",
            "location": "Berlin", "remote": False, "tags": ["go"], "job_types": ["Full-Time"],
            "created_at": now_ts, "description": "<p>Banking APIs.</p>",
        }]},
        "https://jobicy.com/api/v2/remote-jobs": {"jobs": [{
            "jobTitle": "Product Designer", "companyName": "DesignCo", "url": "https://jobicy.com/jobs/1",
            "jobGeo": "UK", "salaryMin": 60000, "salaryMax": 80000, "salaryCurrency": "GBP",
            "jobType": ["Full-Time"], "jobIndustry": ["Design"], "jobExcerpt": "Design systems",
            "pubDate": now_iso,
        }]},
        "https://weworkremotely.com/remote-jobs.rss": f"""<?xml version="1.0"?>
        <rss><channel><item>
          <title>Basecamp: Senior Rails Developer</title>
          <link>https://weworkremotely.com/remote-jobs/basecamp-rails</link>
          <region>Anywhere in the World</region>
          <skills>ruby, rails</skills>
          <type>Full-Time</type>
          <pubDate>{rfc_now}</pubDate>
          <description><![CDATA[<p>Build Basecamp.</p>]]></description>
        </item></channel></rss>""",
    })

    hn = build_job(feeds.hn_job_stories(client)[0], 21.0)
    assert hn["source"] == "yc" and hn["remote"] is True and hn["company"] == "Vercel (YC W20)"

    rem = build_job(feeds.remotive_jobs(client)[0], 21.0)
    assert rem["source"] == "remotive" and rem["market"] == "global" and rem["remote"] is True

    rok = build_job(feeds.remoteok_jobs(client)[0], 21.0)
    assert rok["source"] == "remoteok" and rok["market"] == "us" and "$130,000" in rok["salary_range"]

    him = build_job(feeds.himalayas_jobs(client, pages=2)[0], 21.0)
    assert him["source"] == "himalayas" and him["market"] == "us" and "$180,000" in him["salary_range"]

    arb = build_job(feeds.arbeitnow_jobs(client)[0], 21.0)
    assert arb["source"] == "arbeitnow" and arb["market"] == "europe" and arb["cities"] == ["Berlin"]

    job = build_job(feeds.jobicy_jobs(client)[0], 21.0)
    assert job["source"] == "jobicy" and job["market"] == "europe" and "£60,000" in job["salary_range"]

    wwr = build_job(feeds.weworkremotely_jobs(client)[0], 21.0)
    assert wwr["source"] == "wwr" and wwr["market"] == "global" and wwr["company"] == "Basecamp"

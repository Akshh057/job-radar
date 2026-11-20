from datetime import datetime, timedelta, timezone

from sonar.db import session_scope
from sonar.ingest import job_id_for
from sonar.models import ChannelLink, Job, OAuthToken, Profile, User
from sonar.security import encrypt


def make_student(email="riya@example.com", name="Riya Sharma", chat="1001", gmail=False, **profile) -> int:
    with session_scope() as s:
        u = User(email=email, name=name, role="student")
        s.add(u)
        s.flush()
        defaults = dict(
            roles=["data", "product"], cities=["Bengaluru"], job_types=["internship"],
            skills=["python", "sql", "excel"], resume_text="Riya Sharma. B.Com Gargi College 2026. SQL, Python.",
            remote_ok=True, visible_to_companies=True,
        )
        defaults.update(profile)
        s.add(Profile(user_id=u.id, **defaults))
        if chat:
            s.add(ChannelLink(user_id=u.id, channel="telegram", external_id=chat,
                              last_inbound_at=datetime.now(timezone.utc)))
        if gmail:
            s.add(OAuthToken(user_id=u.id, provider="google", account_email=email,
                             access_token_enc=encrypt("at"), refresh_token_enc=encrypt("rt"),
                             expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                             scopes="openid email https://www.googleapis.com/auth/gmail.send"))
        return u.id


def make_job(url="https://www.linkedin.com/posts/swiggy-activity-1", **kw) -> str:
    fields = dict(
        id=job_id_for(url), post_url=url, title="Product Analyst Intern", company="Swiggy",
        role_category="data", job_type="internship", level="intern", cities=["Bengaluru"],
        skills=["sql", "python"], location="Bengaluru", raw_text="We're hiring a Product Analyst Intern. Mail hr@swiggy.in",
        summary="Analyst intern in Bengaluru.", direct_email="hr@swiggy.in", poster_name="Riya",
        posted_at=datetime.now(timezone.utc) - timedelta(minutes=4),
    )
    fields.update(kw)
    with session_scope() as s:
        s.add(Job(**fields))
    return fields["id"]

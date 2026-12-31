"""Database schema.

Conventions:
- Every table that records an outbound side effect (applications, referral asks,
  outbox messages) carries a uniqueness constraint that makes a duplicate send
  impossible, not just unlikely.
- Status columns are plain text with the allowed values listed next to them; the
  code paths that change them live in sonar/services.
"""

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    BigInteger,
    Boolean,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    desc,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from sonar.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


TS = DateTime(timezone=True)


# ---------------------------------------------------------------- people

class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    email: Mapped[Optional[str]] = mapped_column(String(320), unique=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(20), default="student")  # student | company | admin
    google_sub: Mapped[Optional[str]] = mapped_column(String(64), unique=True)
    alerts_paused: Mapped[bool] = mapped_column(Boolean, default=False)
    # free: daily apply allowance. trial / unlimited: no allowance until plan_until.
    plan: Mapped[str] = mapped_column(String(20), default="free")
    plan_until: Mapped[Optional[datetime]] = mapped_column(TS)
    trial_used: Mapped[bool] = mapped_column(Boolean, default=False)
    # Paid once for Starter: more contacts and apply links than Free, for good (sonar.payments).
    starter_at: Mapped[Optional[datetime]] = mapped_column(TS)
    email_opt_out: Mapped[bool] = mapped_column(Boolean, default=False)  # no emails from HiringSonar itself
    # Free plan: when the last daily digest of matches went out (sonar.services.actions.send_digests).
    last_digest_at: Mapped[Optional[datetime]] = mapped_column(TS)
    # The one email saying their account opens a contact free (sonar.services.free_contact_email).
    free_contact_email_at: Mapped[Optional[datetime]] = mapped_column(TS)
    # Which page or campaign brought them in (?ref=...), for growth reporting.
    ref_source: Mapped[str] = mapped_column(String(100), default="")
    # Two-letter ISO country code from Cloudflare CF-IPCountry at signup (e.g. 'US', 'IN', 'GB').
    country: Mapped[str] = mapped_column(String(8), default="")
    # Invite a friend: this student's share code (/i/<code>), who invited them, whether the
    # inviter has been rewarded for them yet, and the extra daily applications earned so far.
    invite_code: Mapped[Optional[str]] = mapped_column(String(16), unique=True)
    invited_by_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    invite_rewarded: Mapped[bool] = mapped_column(Boolean, default=False)
    bonus_applies: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    profile: Mapped[Optional["Profile"]] = relationship(back_populates="user", uselist=False)
    channels: Mapped[list["ChannelLink"]] = relationship(back_populates="user")


class Profile(Base):
    """What a student wants and what they bring. Drives matching."""

    __tablename__ = "profiles"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    college: Mapped[str] = mapped_column(String(200), default="")
    degree: Mapped[str] = mapped_column(String(200), default="")
    grad_year: Mapped[Optional[int]] = mapped_column(Integer)
    experience_years: Mapped[Optional[int]] = mapped_column(Integer)  # full-time work; None until known
    roles: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)        # role categories
    tracks: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)       # kinds of tech work (sonar.tracks)
    hidden_words: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)  # never match titles with these
    markets: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)      # india | us | europe | global
    cities: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    job_types: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)    # internship | full_time
    remote_ok: Mapped[bool] = mapped_column(Boolean, default=True)
    needs_visa: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # skip jobs that won't sponsor
    job_field: Mapped[str] = mapped_column(String(10), default="")  # '' any | tech | other (sonar.fields)
    min_stipend: Mapped[int] = mapped_column(Integer, default=0)                 # INR / month
    skills: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    resume_path: Mapped[str] = mapped_column(String(500), default="")  # "db:<user_id>", or a legacy disk path
    resume_text: Mapped[str] = mapped_column(Text, default="")
    resume_summary: Mapped[str] = mapped_column(Text, default="")
    # Structured career profile read from the resume: primary_track, tracks, roles, domains,
    # work_themes, core_skills, secondary_skills, work_keywords, source.
    career_profile: Mapped[dict] = mapped_column(JSONB, default=dict)
    visible_to_companies: Mapped[bool] = mapped_column(Boolean, default=False)  # opt-in
    # ask: every send needs a tap. auto: apply to matches >= auto_apply_min_score.
    apply_mode: Mapped[str] = mapped_column(String(10), default="ask")
    auto_apply_min_score: Mapped[int] = mapped_column(Integer, default=80)
    # Resume score and fixes: {"score", "verdict", "strengths": [...], "fixes": [{"issue", "how"}], "source"}.
    resume_review: Mapped[dict] = mapped_column(JSONB, default=dict)
    resume_reviewed_at: Mapped[Optional[datetime]] = mapped_column(TS)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow)

    user: Mapped[User] = relationship(back_populates="profile")


class ResumeFile(Base):
    """The student's resume PDF. Kept in Postgres so every process (web, workers) on any
    host can attach it, and nothing is lost when a container's disk is replaced."""

    __tablename__ = "resume_files"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    uploaded_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class ChannelLink(Base):
    """A chat a student talks to us through (Telegram chat id, WhatsApp number)."""

    __tablename__ = "channel_links"
    __table_args__ = (UniqueConstraint("channel", "external_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(20))  # telegram | whatsapp
    external_id: Mapped[str] = mapped_column(String(64))
    display_name: Mapped[str] = mapped_column(String(200), default="")
    last_inbound_at: Mapped[Optional[datetime]] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    user: Mapped[Optional[User]] = relationship(back_populates="channels")


class OAuthToken(Base):
    __tablename__ = "oauth_tokens"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    provider: Mapped[str] = mapped_column(String(20), primary_key=True)  # google
    account_email: Mapped[str] = mapped_column(String(320), default="")
    access_token_enc: Mapped[str] = mapped_column(Text, default="")
    refresh_token_enc: Mapped[str] = mapped_column(Text, default="")
    expires_at: Mapped[Optional[datetime]] = mapped_column(TS)
    scopes: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow)


# ---------------------------------------------------------------- jobs

class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("ix_jobs_posted", "posted_at"),
        Index("ix_jobs_role_posted", "role_category", desc("posted_at")),
        Index("ix_jobs_search", "search", postgresql_using="gin"),
        Index("ix_jobs_cities", "cities", postgresql_using="gin"),
        Index("ix_jobs_open_to", "open_to", postgresql_using="gin"),
        Index("ix_jobs_dedupe", "dedupe_key", "posted_at"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    # "<company>|<title>", normalised. The same opening reposted by different people within
    # 48 hours shares this key and is saved once (see sonar.ingest.find_duplicate).
    dedupe_key: Mapped[str] = mapped_column(String(300), default="")
    title: Mapped[str] = mapped_column(String(300))
    company: Mapped[str] = mapped_column(String(200), default="")
    location: Mapped[str] = mapped_column(String(200), default="")
    market: Mapped[str] = mapped_column(String(20), default="india")  # india | us | europe | global
    cities: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    remote: Mapped[bool] = mapped_column(Boolean, default=False)
    # Remote jobs: country codes that may apply, or ["*"] for anywhere, [] when unknown (sonar.eligibility).
    open_to: Mapped[list[str]] = mapped_column(ARRAY(String), default=list, server_default="{}")
    role_category: Mapped[str] = mapped_column(String(50), default="")
    job_type: Mapped[str] = mapped_column(String(20), default="")  # internship | full_time | contract
    level: Mapped[str] = mapped_column(String(20), default="")  # intern | fresher | experienced
    min_years: Mapped[Optional[int]] = mapped_column(Integer)
    skills: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    # Structured work profile read from title + description: tracks, domains, work_themes, core_skills, work_keywords.
    work_profile: Mapped[dict] = mapped_column(JSONB, default=dict)
    stipend_min: Mapped[Optional[int]] = mapped_column(Integer)  # INR / month
    stipend_max: Mapped[Optional[int]] = mapped_column(Integer)
    salary_range: Mapped[str] = mapped_column(String(100), default="")
    poster_name: Mapped[str] = mapped_column(String(200), default="")
    poster_title: Mapped[str] = mapped_column(String(300), default="")
    poster_url: Mapped[str] = mapped_column(String(500), default="")
    poster_type: Mapped[str] = mapped_column(String(20), default="company")
    post_url: Mapped[str] = mapped_column(String(1000), unique=True)
    raw_text: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    apply_type: Mapped[str] = mapped_column(String(20), default="dm")  # email | link | dm
    apply_contact: Mapped[str] = mapped_column(String(500), default="")
    direct_email: Mapped[str] = mapped_column(String(320), default="")
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    source: Mapped[str] = mapped_column(String(20), default="linkedin")  # linkedin | x | hn | partner
    is_featured: Mapped[bool] = mapped_column(Boolean, default=False)
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=True)  # found in a post, not on a portal
    # A Job shows its contact; sonar.services.contact.LockedJob (free plan, post-only jobs) doesn't.
    contact_locked = False
    more_here = 0  # further jobs at the same company, folded away in a list (routes_public._query_jobs)

    @property
    def has_email(self) -> bool:
        return bool(self.direct_email)

    ai_extracted: Mapped[bool] = mapped_column(Boolean, default=False)
    posted_to_channel: Mapped[bool] = mapped_column(Boolean, default=False)
    posted_channels: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)  # channel keys: tech, general
    # tech | other (sonar.fields). '' until worked out; the scheduler fills it within a minute.
    field: Mapped[str] = mapped_column(String(10), default="", index=True)
    # Worked out by sonar.quality from the title and post; quality_v says by which version of its rules.
    rank: Mapped[int] = mapped_column(SmallInteger, default=2, server_default="2")  # 0 hidden, 1 core tech, 2 the rest
    exp_years: Mapped[Optional[int]] = mapped_column(SmallInteger)
    group_key: Mapped[str] = mapped_column(String(300), default="", server_default="", index=True)
    visa: Mapped[str] = mapped_column(String(3), default="", server_default="")  # yes | no | '' (sonar.visa)
    h1b: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # the company's approvals last year (sonar.h1b)
    is_repeat: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")  # a newer copy is shown
    quality_v: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0", index=True)
    views_count: Mapped[int] = mapped_column(Integer, default=0)
    posted_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    # Known to be open until then: a feed's own closing date, or a few days after we last saw the job on the
    # employer's page. Past it, the job is closed and leaves the lists. None: nobody told us.
    open_until: Mapped[Optional[datetime]] = mapped_column(TS, index=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    search: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english', coalesce(title,'') || ' ' || coalesce(company,'') || ' ' || "
            "coalesce(location,'') || ' ' || coalesce(summary,''))",
            persisted=True,
        ),
    )


class Match(Base):
    __tablename__ = "matches"
    __table_args__ = (UniqueConstraint("user_id", "job_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    score: Mapped[int] = mapped_column(Integer)
    reasons: Mapped[list[str]] = mapped_column(JSONB, default=list)
    status: Mapped[str] = mapped_column(String(20), default="new")  # new | notified | applied | referral | skipped
    notified_at: Mapped[Optional[datetime]] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    job: Mapped[Job] = relationship()


class Application(Base):
    """One application per student per job. Sent from the student's own Gmail."""

    __tablename__ = "applications"
    __table_args__ = (UniqueConstraint("user_id", "job_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    # draft | queued | sent | replied | interview | rejected | offer | failed | manual
    status: Mapped[str] = mapped_column(String(20), default="draft")
    to_email: Mapped[str] = mapped_column(String(320), default="")
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    gmail_message_id: Mapped[str] = mapped_column(String(100), default="")
    gmail_thread_id: Mapped[str] = mapped_column(String(100), default="")
    rfc_message_id: Mapped[str] = mapped_column(String(300), default="")  # Message-ID header we set
    error: Mapped[str] = mapped_column(Text, default="")
    auto: Mapped[bool] = mapped_column(Boolean, default=False)  # sent by auto-apply, not a tap
    sent_at: Mapped[Optional[datetime]] = mapped_column(TS)
    followups_sent: Mapped[int] = mapped_column(Integer, default=0)
    # When a follow-up becomes due. We can't see replies (gmail.send only), so we ask first.
    next_followup_at: Mapped[Optional[datetime]] = mapped_column(TS, index=True)
    followup_asked_at: Mapped[Optional[datetime]] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    job: Mapped[Job] = relationship()


class Referrer(Base):
    """Someone who publicly posted that they give referrals at a company."""

    __tablename__ = "referrers"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_key: Mapped[str] = mapped_column(String(200), index=True)  # normalised company name
    company: Mapped[str] = mapped_column(String(200), default="")
    name: Mapped[str] = mapped_column(String(200), default="")
    headline: Mapped[str] = mapped_column(String(300), default="")  # their job there, e.g. "Engineer at Rubrik"
    evidence: Mapped[str] = mapped_column(String(400), default="")  # words from the post that offer referrals
    profile_url: Mapped[str] = mapped_column(String(500), default="")
    post_url: Mapped[str] = mapped_column(String(1000), unique=True)
    email: Mapped[str] = mapped_column(String(320), default="")
    found_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class HiringManager(Base):
    """Cached hiring manager / team lead contact per (company, team), verified once and reused."""

    __tablename__ = "hiring_managers"
    __table_args__ = (UniqueConstraint("company_key", "team_key", name="uq_hiring_manager_company_team"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_key: Mapped[str] = mapped_column(String(120), index=True)
    team_key: Mapped[str] = mapped_column(String(40))
    company: Mapped[str] = mapped_column(String(200), default="")
    domain: Mapped[str] = mapped_column(String(200), default="")
    name: Mapped[str] = mapped_column(String(200), default="")
    title: Mapped[str] = mapped_column(String(300), default="")
    linkedin_url: Mapped[str] = mapped_column(String(500), default="")
    email: Mapped[str] = mapped_column(String(320), default="")
    verify_status: Mapped[str] = mapped_column(String(20), default="none")  # valid | catchall | invalid | unverified | none
    source: Mapped[str] = mapped_column(String(40), default="none")  # hunter | verify_api | smtp | none
    checked_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class CompanyBrief(Base):
    """Cached, source-grounded company context (funding, YC batch, product, ATS board) per company.

    Built once per company (30-day TTL) so AI cost scales with companies, never jobs x students,
    and outbound cold emails never guess or invent funding/product claims.
    """

    __tablename__ = "company_briefs"

    company_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    company: Mapped[str] = mapped_column(String(200), default="")
    website: Mapped[str] = mapped_column(String(500), default="")
    product: Mapped[str] = mapped_column(String(500), default="")
    yc_batch: Mapped[str] = mapped_column(String(30), default="")
    funding_stage: Mapped[str] = mapped_column(String(60), default="")
    funding_amount: Mapped[str] = mapped_column(String(60), default="")
    funding_date: Mapped[str] = mapped_column(String(40), default="")
    investors: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    tech_stack: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    source_url: Mapped[str] = mapped_column(String(1000), default="")
    source_urls: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    ats_board: Mapped[str] = mapped_column(String(200), default="")  # e.g. greenhouse:acme, lever:acme, ashby:acme
    is_recently_funded: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    checked_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class CompanyLogo(Base):
    """A company's logo, fetched once and served by us (sonar.services.logos)."""

    __tablename__ = "company_logos"

    company_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    company: Mapped[str] = mapped_column(String(200), default="")
    source_url: Mapped[str] = mapped_column(String(1000), default="")  # a logo the job feed gave us
    domain: Mapped[str] = mapped_column(String(200), default="")
    image: Mapped[Optional[bytes]] = mapped_column(LargeBinary)  # None: looked for, not found
    mime: Mapped[str] = mapped_column(String(40), default="")
    checked_at: Mapped[Optional[datetime]] = mapped_column(TS)


class ReferralRequest(Base):
    __tablename__ = "referral_requests"
    __table_args__ = (UniqueConstraint("user_id", "job_id", "referrer_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    referrer_id: Mapped[int] = mapped_column(ForeignKey("referrers.id", ondelete="CASCADE"))
    # draft | approved | sent | accepted | declined | manual (no email: student DMs on LinkedIn)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    subject: Mapped[str] = mapped_column(String(300), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    gmail_thread_id: Mapped[str] = mapped_column(String(100), default="")
    sent_at: Mapped[Optional[datetime]] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    referrer: Mapped[Referrer] = relationship()
    job: Mapped[Job] = relationship()


# ---------------------------------------------------------------- companies

class Company(Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    website: Mapped[str] = mapped_column(String(300), default="")
    about: Mapped[str] = mapped_column(Text, default="")
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class Opening(Base):
    __tablename__ = "openings"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    role_category: Mapped[str] = mapped_column(String(50), default="")
    job_type: Mapped[str] = mapped_column(String(20), default="internship")
    cities: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    remote: Mapped[bool] = mapped_column(Boolean, default=False)
    skills: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    stipend_min: Mapped[Optional[int]] = mapped_column(Integer)
    stipend_max: Mapped[Optional[int]] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | closed
    # AI recruiting: the company's brief in their own words, and the role profile the
    # agent builds from it (must-haves, interview questions, rubric, work task), which
    # the company confirms before anyone is contacted.
    brief: Mapped[str] = mapped_column(Text, default="")
    profile: Mapped[dict] = mapped_column(JSONB, default=dict)
    profile_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    # Pipeline steps the company chose: interview, assessment.
    steps: Mapped[list[str]] = mapped_column(ARRAY(String), default=lambda: ["interview"])
    pass_score: Mapped[int] = mapped_column(Integer, default=60)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    company: Mapped[Company] = relationship()


class Screening(Base):
    """One candidate in an opening's pipeline: sourced from our network or uploaded by
    the company, then AI-interviewed, optionally given a work task, and ranked.

    stage: sourced | invited | interviewing | interviewed | task_sent | task_submitted
           | shortlisted | rejected
    The token in the candidate's link is their only credential for the interview pages.
    """

    __tablename__ = "screenings"
    __table_args__ = (
        UniqueConstraint("opening_id", "user_id"),
        Index("ix_screenings_opening_stage", "opening_id", "stage"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    opening_id: Mapped[int] = mapped_column(ForeignKey("openings.id", ondelete="CASCADE"))
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(20), default="network")  # network | uploaded
    name: Mapped[str] = mapped_column(String(200), default="")
    email: Mapped[str] = mapped_column(String(320), default="")         # uploaded candidates only
    token: Mapped[str] = mapped_column(String(64), unique=True)
    stage: Mapped[str] = mapped_column(String(20), default="sourced")
    fit_score: Mapped[Optional[int]] = mapped_column(Integer)
    # Interview: [{"q": ..., "a": ..., "secs": int, "pasted": bool}]
    answers: Mapped[list[dict]] = mapped_column(JSONB, default=list)
    interview_started_at: Mapped[Optional[datetime]] = mapped_column(TS)
    interview_done_at: Mapped[Optional[datetime]] = mapped_column(TS)
    interview_score: Mapped[Optional[int]] = mapped_column(Integer)
    # {"criteria": [{"name", "score", "evidence"}], "summary", "strengths", "improve", "red_flags"}
    interview_report: Mapped[dict] = mapped_column(JSONB, default=dict)
    task_answer: Mapped[str] = mapped_column(Text, default="")
    task_submitted_at: Mapped[Optional[datetime]] = mapped_column(TS)
    task_score: Mapped[Optional[int]] = mapped_column(Integer)
    task_report: Mapped[dict] = mapped_column(JSONB, default=dict)
    feedback: Mapped[str] = mapped_column(Text, default="")  # sent to the candidate if rejected
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(TS, default=utcnow, onupdate=utcnow)

    opening: Mapped[Opening] = relationship()
    user: Mapped[Optional[User]] = relationship()

    @property
    def total_score(self) -> Optional[int]:
        parts = [x for x in (self.interview_score, self.task_score) if x is not None]
        return round(sum(parts) / len(parts)) if parts else None


class CompanyLead(Base):
    """'Talk to us' requests from the for-companies page."""

    __tablename__ = "company_leads"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(320))
    company: Mapped[str] = mapped_column(String(200), default="")
    need: Mapped[str] = mapped_column(String(40), default="")   # full_pipeline | source_more | screen_pile | ...
    hires: Mapped[str] = mapped_column(String(40), default="")
    message: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class LeadOutreach(Base):
    """A company the founders contacted (or skipped) from /admin/leads, so it leaves the list."""

    __tablename__ = "lead_outreach"

    company_key: Mapped[str] = mapped_column(String(200), primary_key=True)  # ai.normalise_company
    company: Mapped[str] = mapped_column(String(200), default="")
    job_id: Mapped[Optional[str]] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(20), default="contacted")  # contacted | skipped
    by_user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class InterviewInvite(Base):
    """A company picked a student without the student applying."""

    __tablename__ = "interview_invites"
    __table_args__ = (UniqueConstraint("opening_id", "user_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    opening_id: Mapped[int] = mapped_column(ForeignKey("openings.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="sent")  # sent | booked | declined | cancelled
    # After the interview: selected | not_selected. Students who aren't picked get the reason.
    outcome: Mapped[str] = mapped_column(String(20), default="")
    feedback: Mapped[str] = mapped_column(Text, default="")
    slots: Mapped[list[str]] = mapped_column(JSONB, default=list)  # ISO datetimes
    booked_slot: Mapped[Optional[datetime]] = mapped_column(TS)
    note: Mapped[str] = mapped_column(Text, default="")
    meeting_link: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    opening: Mapped[Opening] = relationship()
    user: Mapped[User] = relationship()


class SavedJob(Base):
    __tablename__ = "saved_jobs"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

    job: Mapped["Job"] = relationship()


class ColdEmailStory(Base):
    """A cold email a student sent that got a reply, shared (redacted) for the public wall."""

    __tablename__ = "cold_email_stories"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    category: Mapped[str] = mapped_column(String(40), default="")  # tech, consulting, startup, ...
    company: Mapped[str] = mapped_column(String(200), default="")
    subject: Mapped[str] = mapped_column(String(300), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    outcome: Mapped[str] = mapped_column(String(200), default="")  # "Got an interview", ...
    credit: Mapped[str] = mapped_column(String(200), default="")   # name/college if they want credit
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


# ---------------------------------------------------------------- plumbing

class OutboxMessage(Base):
    """Every outbound message is written here first, inside the same transaction as
    the state change that caused it, then delivered by a worker. The unique
    idempotency_key means retries and double-taps can never send twice."""

    __tablename__ = "outbox"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True)
    channel: Mapped[str] = mapped_column(String(20))  # telegram | whatsapp | email
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | sending | sent | dead
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    provider_ref: Mapped[str] = mapped_column(String(200), default="")
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    sent_at: Mapped[Optional[datetime]] = mapped_column(TS)


class Task(Base):
    """Postgres-backed job queue. Workers claim rows with FOR UPDATE SKIP LOCKED."""

    __tablename__ = "tasks"
    __table_args__ = (Index("ix_tasks_ready", "status", "run_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued | running | done | dead
    run_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    locked_at: Mapped[Optional[datetime]] = mapped_column(TS)
    last_error: Mapped[str] = mapped_column(Text, default="")
    # Only one queued/running task per dedupe key (partial unique index in migration).
    dedupe_key: Mapped[Optional[str]] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(TS)


Index(
    "uq_tasks_dedupe_active",
    Task.dedupe_key,
    unique=True,
    postgresql_where=(Task.status.in_(["queued", "running"])) & (Task.dedupe_key.isnot(None)),
)


class AlertSubscription(Base):
    """Job alerts by email, no account needed (sonar.services.job_alerts). `keywords` is the job list's own
    address, e.g. "/visa-sponsorship-jobs/software?exp=0-1". Nothing is sent until confirmed_at is set."""

    __tablename__ = "alert_subscriptions"
    __table_args__ = (UniqueConstraint("email", "keywords"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    email: Mapped[str] = mapped_column(String(320))
    telegram_handle: Mapped[str] = mapped_column(String(100), default="")
    keywords: Mapped[str] = mapped_column(String(300), default="")
    city: Mapped[str] = mapped_column(String(100), default="")
    market: Mapped[str] = mapped_column(String(20), default="india")
    country: Mapped[str] = mapped_column(String(8), default="", server_default="")
    ref_source: Mapped[str] = mapped_column(String(100), default="", server_default="")
    confirm_sent_at: Mapped[Optional[datetime]] = mapped_column(TS)
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(TS)
    stopped_at: Mapped[Optional[datetime]] = mapped_column(TS)
    last_sent_at: Mapped[Optional[datetime]] = mapped_column(TS)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)


class ApplyOpen(Base):
    """A company apply link opened on the free plan (sonar.services.applies)."""

    __tablename__ = "apply_opens"
    __table_args__ = (Index("ix_apply_opens_user", "user_id", "created_at"),
                      Index("ix_apply_opens_visitor", "visitor", "created_at"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    visitor: Mapped[str] = mapped_column(String(32), default="", server_default="")
    job_id: Mapped[str] = mapped_column(String(32), ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, server_default=func.now())


class ContactOpen(Base):
    """A hidden job's contact opened free by someone without Pro (sonar.services.contact)."""

    __tablename__ = "contact_opens"

    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(32), ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True, index=True)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow, server_default=func.now())


class FeaturedSubmission(Base):
    __tablename__ = "featured_submissions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(300))
    location: Mapped[str] = mapped_column(String(200), default="")
    apply_url: Mapped[str] = mapped_column(String(500))
    description: Mapped[str] = mapped_column(Text)
    contact_email: Mapped[str] = mapped_column(String(320))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    status: Mapped[str] = mapped_column(String(30), default="pending_payment")
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())


class RateLimit(Base):
    """Fixed-window request counters shared by every web process (see sonar.web.ratelimit)."""

    __tablename__ = "rate_limits"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    window_start: Mapped[datetime] = mapped_column(TS, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)


class SeenPost(Base):
    """Every social post we have found, so each is fetched and read once. On 31 Dec 2026 one LinkedIn post was read
    4 times and one Bluesky post 10 times, which used up the day's free AI reads by breakfast."""

    __tablename__ = "seen_posts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)  # ingest.job_id_for(url)
    source: Mapped[str] = mapped_column(String(20))
    waiting: Mapped[bool] = mapped_column(Boolean, index=True)  # not read by the AI yet
    raw: Mapped[Optional[dict]] = mapped_column(JSONB)  # the post itself, while it waits
    tries: Mapped[int] = mapped_column(Integer, default=0)
    seen_at: Mapped[datetime] = mapped_column(TS, server_default=func.now(), index=True)


class LoginCode(Base):
    """A 6-digit sign-in code sent by email. Only an HMAC of the code is kept."""

    __tablename__ = "login_codes"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), index=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(TS)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(TS, default=utcnow)

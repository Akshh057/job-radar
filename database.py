"""
Database layer for HiringSonar.
Manages job storage, deduplication, Telegram broadcast tracking, and featured listings.
"""

import sqlite3
import json
import hashlib
import os
import re
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DB_PATH = os.path.join(BASE_DIR, "data", "jobs.db")

def compute_snowflake_posted_at(post_url: str) -> str:
    """Extract exact millisecond timestamp from LinkedIn 64-bit snowflake ID."""
    m = re.search(r'activity-(\d+)', post_url)
    if m:
        try:
            ms = int(m.group(1)) >> 22
            return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()
        except Exception:
            pass
    return datetime.now(timezone.utc).isoformat()

def get_connection(db_path: str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    return conn

def init_db(db_path: str = DEFAULT_DB_PATH):
    """Initialize database tables with WAL mode and indexes."""
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        
        # Main jobs table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                company TEXT NOT NULL,
                location TEXT DEFAULT 'Remote',
                market TEXT DEFAULT 'india',
                poster_name TEXT DEFAULT '',
                poster_title TEXT DEFAULT '',
                poster_url TEXT DEFAULT '',
                post_url TEXT UNIQUE NOT NULL,
                raw_text TEXT NOT NULL,
                summary TEXT NOT NULL,
                apply_type TEXT DEFAULT 'dm',
                apply_contact TEXT DEFAULT '',
                tags TEXT DEFAULT '[]',
                is_featured INTEGER DEFAULT 0,
                posted_to_telegram INTEGER DEFAULT 0,
                telegram_message_id INTEGER DEFAULT NULL,
                created_at TEXT NOT NULL,
                posted_at TEXT DEFAULT '',
                views_count INTEGER DEFAULT 0,
                cold_dm_pitch TEXT DEFAULT '',
                direct_email TEXT DEFAULT '',
                poster_type TEXT DEFAULT 'company',
                experience_level TEXT DEFAULT '',
                salary_range TEXT DEFAULT '',
                source TEXT DEFAULT 'linkedin'
            )
        """)
        
        # VIP Alert Subscriptions table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS vip_alerts (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                telegram_handle TEXT DEFAULT '',
                role_keywords TEXT DEFAULT '',
                city_filter TEXT DEFAULT '',
                market TEXT DEFAULT 'india',
                created_at TEXT NOT NULL
            )
        """)
        
        # Backward compatibility migrations
        migrations = [
            "ALTER TABLE jobs ADD COLUMN market TEXT DEFAULT 'india'",
            "ALTER TABLE jobs ADD COLUMN cold_dm_pitch TEXT DEFAULT ''",
            "ALTER TABLE jobs ADD COLUMN posted_at TEXT DEFAULT ''",
            "ALTER TABLE jobs ADD COLUMN direct_email TEXT DEFAULT ''",
            "ALTER TABLE jobs ADD COLUMN poster_type TEXT DEFAULT 'company'",
            "ALTER TABLE jobs ADD COLUMN experience_level TEXT DEFAULT ''",
            "ALTER TABLE jobs ADD COLUMN salary_range TEXT DEFAULT ''",
            "ALTER TABLE jobs ADD COLUMN source TEXT DEFAULT 'linkedin'"
        ]
        for m in migrations:
            try:
                cursor.execute(m)
            except Exception:
                pass

        # Indexes for fast lookup & recency sorting
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_jobs_posted ON jobs(posted_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_jobs_telegram ON jobs(posted_to_telegram)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_jobs_featured ON jobs(is_featured DESC, created_at DESC)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_jobs_market ON jobs(market)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source)")
        conn.commit()

def generate_job_id(post_url: str) -> str:
    """Generate deterministic unique ID from post URL."""
    clean_url = post_url.strip().lower()
    # Strip tracking parameters only (utm_*, ref, etc.), keep identifying query params like ?id=
    clean_url = re.sub(r'([?&])(?:utm_[a-z]+|ref|trk|trackingId|originalSubdomain)=[^&]*', '', clean_url)
    clean_url = re.sub(r'[?&]$', '', clean_url)
    return hashlib.sha256(clean_url.encode("utf-8")).hexdigest()[:16]

def save_job(job: Dict[str, Any], db_path: str = DEFAULT_DB_PATH) -> bool:
    """
    Saves a job if not already present.
    Returns True if inserted, False if already exists.
    """
    post_url = job.get("post_url", "").strip()
    if not post_url:
        return False
        
    job_id = job.get("id") or generate_job_id(post_url)
    tags_json = json.dumps(job.get("tags", [])) if isinstance(job.get("tags"), list) else job.get("tags", "[]")
    now_iso = datetime.now(timezone.utc).isoformat()
    posted_at = job.get("posted_at") or compute_snowflake_posted_at(post_url)
    
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        try:
            cursor.execute("""
                INSERT INTO jobs (
                    id, title, company, location, market, poster_name, poster_title,
                    poster_url, post_url, raw_text, summary, apply_type,
                    apply_contact, tags, is_featured, posted_to_telegram,
                    created_at, posted_at, views_count, cold_dm_pitch,
                    direct_email, poster_type, experience_level, salary_range, source
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                job_id,
                job.get("title", "Software Engineer"),
                job.get("company", "Direct Hire"),
                job.get("location", "Remote"),
                job.get("market", "india"),
                job.get("poster_name", ""),
                job.get("poster_title", ""),
                job.get("poster_url", ""),
                post_url,
                job.get("raw_text", ""),
                job.get("summary", ""),
                job.get("apply_type", "dm"),
                job.get("apply_contact", ""),
                tags_json,
                1 if job.get("is_featured") else 0,
                1 if job.get("posted_to_telegram") else 0,
                job.get("created_at", now_iso),
                posted_at,
                0,
                job.get("cold_dm_pitch", ""),
                job.get("direct_email", ""),
                job.get("poster_type", "company"),
                job.get("experience_level", ""),
                job.get("salary_range", ""),
                job.get("source", "linkedin")
            ))
            conn.commit()
            return True
        except sqlite3.IntegrityError:
            # Job already exists
            return False

def save_vip_alert(data: Dict[str, Any], db_path: str = DEFAULT_DB_PATH) -> bool:
    """Save user alert subscription."""
    email = data.get("email", "").strip().lower()
    if not email or "@" not in email:
        return False
    sub_id = hashlib.sha256(f"{email}-{data.get('role_keywords', '')}".encode()).hexdigest()[:16]
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        try:
            cursor.execute("""
                INSERT OR REPLACE INTO vip_alerts (
                    id, email, telegram_handle, role_keywords, city_filter, market, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                sub_id,
                email,
                data.get("telegram_handle", "").strip(),
                data.get("role_keywords", "").strip(),
                data.get("city_filter", "").strip(),
                data.get("market", "india"),
                now_iso
            ))
            conn.commit()
            return True
        except Exception as e:
            print(f"[DB Error] save_vip_alert: {e}")
            return False

def job_exists(post_url: str, db_path: str = DEFAULT_DB_PATH) -> bool:
    job_id = generate_job_id(post_url)
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM jobs WHERE id = ? OR post_url = ?", (job_id, post_url))
        return cursor.fetchone() is not None

def get_unposted_telegram_jobs(limit: int = 10, db_path: str = DEFAULT_DB_PATH) -> List[Dict[str, Any]]:
    """Retrieve jobs that haven't been broadcasted to Telegram yet."""
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT * FROM jobs 
            WHERE posted_to_telegram = 0 
            ORDER BY is_featured DESC, COALESCE(NULLIF(posted_at, ''), created_at) DESC 
            LIMIT ?
        """, (limit,))
        rows = cursor.fetchall()
        result = []
        for r in rows:
            d = dict(r)
            try:
                d["tags"] = json.loads(d.get("tags") or "[]")
            except Exception:
                d["tags"] = []
            result.append(d)
        return result

def mark_telegram_posted(job_id: str, message_id: Optional[int] = None, db_path: str = DEFAULT_DB_PATH):
    """Mark job as successfully posted to Telegram."""
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE jobs 
            SET posted_to_telegram = 1, telegram_message_id = ? 
            WHERE id = ?
        """, (message_id, job_id))
        conn.commit()

def get_jobs(
    query: Optional[str] = None,
    market: Optional[str] = None,
    city: Optional[str] = None,
    remote_only: bool = False,
    tag: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
    db_path: str = DEFAULT_DB_PATH
) -> List[Dict[str, Any]]:
    """Query jobs with search, market segmentation (india vs global), and city filter."""
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        
        conditions = []
        params = []
        
        if market:
            conditions.append("market = ?")
            params.append(market.lower().strip())
            
        if city:
            c_like = f"%{city.strip()}%"
            conditions.append("location LIKE ?")
            params.append(c_like)
            
        if query:
            q_like = f"%{query}%"
            conditions.append("(title LIKE ? OR company LIKE ? OR summary LIKE ? OR tags LIKE ? OR location LIKE ?)")
            params.extend([q_like, q_like, q_like, q_like, q_like])
            
        if remote_only:
            conditions.append("(LOWER(location) LIKE '%remote%' OR LOWER(title) LIKE '%remote%')")
            
        if tag:
            t_like = f"%\"{tag}\"%"
            conditions.append("tags LIKE ?")
            params.append(t_like)
            
        where_clause = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        sql = f"""
            SELECT * FROM jobs 
            {where_clause}
            ORDER BY is_featured DESC, COALESCE(NULLIF(posted_at, ''), created_at) DESC 
            LIMIT ? OFFSET ?
        """
        params.extend([limit, offset])
        
        cursor.execute(sql, params)
        rows = cursor.fetchall()
        
        result = []
        for r in rows:
            d = dict(r)
            try:
                d["tags"] = json.loads(d.get("tags") or "[]")
            except Exception:
                d["tags"] = []
            result.append(d)
        return result

def get_job_by_id(job_id: str, db_path: str = DEFAULT_DB_PATH) -> Optional[Dict[str, Any]]:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))
        row = cursor.fetchone()
        if not row:
            return None
        d = dict(row)
        try:
            d["tags"] = json.loads(d.get("tags") or "[]")
        except Exception:
            d["tags"] = []
        return d

def increment_job_view(job_id: str, db_path: str = DEFAULT_DB_PATH):
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE jobs SET views_count = views_count + 1 WHERE id = ?", (job_id,))
        conn.commit()

def save_featured_submission(sub: Dict[str, Any], db_path: str = DEFAULT_DB_PATH) -> int:
    """Save an employer's self-serve job submission."""
    tags_json = json.dumps(sub.get("tags", [])) if isinstance(sub.get("tags"), list) else "[]"
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO featured_submissions (
                company, title, location, apply_url, description,
                contact_email, tags, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending_payment', ?)
        """, (
            sub.get("company", ""),
            sub.get("title", ""),
            sub.get("location", "Remote"),
            sub.get("apply_url", ""),
            sub.get("description", ""),
            sub.get("contact_email", ""),
            tags_json,
            now_iso
        ))
        conn.commit()
        return cursor.lastrowid

def purge_stale_and_invalid_jobs(max_age_days: float = 3.0, db_path: str = DEFAULT_DB_PATH) -> int:
    """
    Purges stale posts older than max_age_days (via snowflake ID calculation)
    and removes rants, engagement farming, or generic role placeholders.
    """
    import re
    now = datetime.now(timezone.utc)
    deleted_ids = []
    
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, title, post_url, raw_text, is_featured FROM jobs")
        rows = cursor.fetchall()
        
        for r in rows:
            # Never purge user-submitted featured listings
            if r["is_featured"]:
                continue
                
            job_id = r["id"]
            title_lower = r["title"].lower().strip()
            raw_lower = r["raw_text"].lower()
            post_url = r["post_url"]
            
            # Check 1: Generic or invalid title
            if title_lower in ["software engineer / tech role", "strong engineer", "motivated full stack web engineer"]:
                deleted_ids.append(job_id)
                continue
                
            # Check 2: Rants / engagement farming detection
            rant_signals = [
                "toxic trend", "engagement farming", "end the \"dm me", "end the 'dm me",
                "ka naya trend", "recruiters must", "dear recruiters", "request to recruiters",
                "hiring ke naam par", "why do recruiters", "use up their scarce"
            ]
            if any(sig in raw_lower for sig in rant_signals):
                deleted_ids.append(job_id)
                continue
                
            # Check 3: Snowflake ID age calculation
            m = re.search(r'activity-(\d+)', post_url)
            if m:
                act_id = int(m.group(1))
                ms = act_id >> 22
                try:
                    dt = datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)
                    age_days = (now - dt).total_seconds() / 86400.0
                    if age_days > max_age_days:
                        deleted_ids.append(job_id)
                        continue
                except Exception:
                    pass
                    
        if deleted_ids:
            placeholders = ",".join(["?"] * len(deleted_ids))
            cursor.execute(f"DELETE FROM jobs WHERE id IN ({placeholders})", deleted_ids)
            conn.commit()
            
    return len(deleted_ids)

def get_stats(db_path: str = DEFAULT_DB_PATH) -> Dict[str, Any]:
    with get_connection(db_path) as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM jobs")
        total_jobs = cursor.fetchone()[0]
        
        cursor.execute("SELECT COUNT(*) FROM jobs WHERE market = 'india'")
        india_jobs = cursor.fetchone()[0]
        
        cursor.execute("SELECT COUNT(*) FROM jobs WHERE market = 'global'")
        global_jobs = cursor.fetchone()[0]

        cursor.execute("SELECT COUNT(*) FROM jobs WHERE posted_to_telegram = 1")
        telegram_alerts = cursor.fetchone()[0]
        
        cursor.execute("SELECT COUNT(*) FROM jobs WHERE is_featured = 1")
        featured_count = cursor.fetchone()[0]
        
        cursor.execute("SELECT COALESCE(SUM(views_count), 0) FROM jobs")
        total_views = cursor.fetchone()[0]
        
        return {
            "total_jobs": total_jobs,
            "india_jobs": india_jobs,
            "global_jobs": global_jobs,
            "telegram_alerts": telegram_alerts,
            "featured_jobs": featured_count,
            "total_views": total_views
        }

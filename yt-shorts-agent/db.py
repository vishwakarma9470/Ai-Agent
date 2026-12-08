from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DB_PATH = Path("pipeline.db")

ANALYTICS_COLUMNS = {
    "hook_text": "TEXT",
    "youtube_video_id": "TEXT",
    "published_at": "TEXT",
    "views_48h": "INTEGER",
    "engaged_views_48h": "INTEGER",
    "engaged_view_rate": "REAL",
    "impressions_48h": "INTEGER",
    "ctr_48h": "REAL",
    "avg_view_duration_sec": "REAL",
    "avg_view_percentage": "REAL",
    "performance_score": "REAL",
    "analytics_synced_at": "TEXT",
}


def _migrate_schema(conn: sqlite3.Connection) -> None:
    existing = {
        row[1] for row in conn.execute("PRAGMA table_info(topics)").fetchall()
    }
    for col_name, col_type in ANALYTICS_COLUMNS.items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE topics ADD COLUMN {col_name} {col_type}")
    conn.commit()


def init_db(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS topics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_video_id TEXT UNIQUE,
            source_title TEXT NOT NULL,
            generated_title TEXT,
            views_at_discovery INTEGER,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    _migrate_schema(conn)
    return conn


def is_video_or_title_used(conn: sqlite3.Connection, video_id: str, title: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM topics WHERE source_video_id = ? OR LOWER(source_title) = LOWER(?)",
        (video_id, title.strip()),
    ).fetchone()
    return row is not None


def save_topic(
    conn: sqlite3.Connection,
    source_video_id: str,
    source_title: str,
    generated_title: str,
    views: int,
    status: str = "PENDING_APPROVAL",
    hook_text: str = "",
) -> None:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        """
        INSERT INTO topics
            (source_video_id, source_title, generated_title, views_at_discovery, status, created_at, hook_text)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_video_id) DO UPDATE SET
            generated_title = excluded.generated_title,
            status = excluded.status,
            hook_text = excluded.hook_text
        """,
        (source_video_id, source_title, generated_title, views, status, now_iso, hook_text),
    )
    conn.commit()


def mark_video_published(
    conn: sqlite3.Connection,
    generated_title: str,
    youtube_video_id: str,
    published_at_iso: str,
    hook_text: str = "",
) -> None:
    """Attach the live YouTube video ID and publish timestamp to the topic row."""
    cur = conn.execute(
        """
        UPDATE topics
        SET youtube_video_id = ?,
            published_at = ?,
            hook_text = COALESCE(NULLIF(?, ''), hook_text),
            status = 'PUBLISHED'
        WHERE id = (
            SELECT id FROM topics
            WHERE generated_title = ?
            ORDER BY id DESC
            LIMIT 1
        )
        """,
        (youtube_video_id, published_at_iso, hook_text, generated_title),
    )
    # Fallback insert if upload_short.py was triggered manually without main.py
    if cur.rowcount == 0:
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            """
            INSERT INTO topics
                (source_video_id, source_title, generated_title, views_at_discovery,
                 status, created_at, hook_text, youtube_video_id, published_at)
            VALUES (?, ?, ?, 0, 'PUBLISHED', ?, ?, ?, ?)
            """,
            (
                f"manual_{youtube_video_id}",
                generated_title,
                generated_title,
                now_iso,
                hook_text,
                youtube_video_id,
                published_at_iso,
            ),
        )
    conn.commit()


def get_videos_due_for_analytics(
    conn: sqlite3.Connection,
    min_age_hours: int = 48,
) -> list[dict[str, Any]]:
    """Return published videos older than min_age_hours that have not been synced yet."""
    cutoff_iso = (
        datetime.now(timezone.utc) - timedelta(hours=min_age_hours)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        """
        SELECT id, youtube_video_id, generated_title, hook_text, published_at
        FROM topics
        WHERE status = 'PUBLISHED'
          AND youtube_video_id IS NOT NULL
          AND published_at IS NOT NULL
          AND published_at <= ?
          AND analytics_synced_at IS NULL
        ORDER BY published_at ASC
        """,
        (cutoff_iso,),
    ).fetchall()
    return [dict(r) for r in rows]


def update_video_analytics(
    conn: sqlite3.Connection,
    youtube_video_id: str,
    metrics: dict[str, Any],
    mark_synced: bool = True,
) -> None:
    synced_at = (
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if mark_synced
        else None
    )
    conn.execute(
        """
        UPDATE topics
        SET views_48h = ?,
            engaged_views_48h = ?,
            engaged_view_rate = ?,
            impressions_48h = ?,
            ctr_48h = ?,
            avg_view_duration_sec = ?,
            avg_view_percentage = ?,
            performance_score = ?,
            analytics_synced_at = COALESCE(?, analytics_synced_at)
        WHERE youtube_video_id = ?
        """,
        (
            metrics["views"],
            metrics["engaged_views"],
            metrics["engaged_view_rate"],
            metrics["impressions"],
            metrics["ctr_pct"],
            metrics["avg_view_duration_sec"],
            metrics["avg_view_percentage"],
            metrics["performance_score"],
            synced_at,
            youtube_video_id,
        ),
    )
    conn.commit()


def get_top_performing_hooks(
    conn: sqlite3.Connection,
    limit: int = 5,
    min_views: int = 20,
) -> list[dict[str, Any]]:
    """Fetch top-scoring historical hooks to guide future script generation."""
    rows = conn.execute(
        """
        SELECT generated_title, hook_text, views_48h, engaged_view_rate,
               ctr_48h, avg_view_duration_sec, avg_view_percentage, performance_score
        FROM topics
        WHERE performance_score IS NOT NULL
          AND hook_text IS NOT NULL
          AND TRIM(hook_text) != ''
          AND COALESCE(views_48h, 0) >= ?
        ORDER BY performance_score DESC
        LIMIT ?
        """,
        (min_views, limit),
    ).fetchall()
    return [dict(r) for r in rows]
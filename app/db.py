from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from .config import DB_PATH


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY,
                platform TEXT NOT NULL CHECK(platform IN ('youtube','tiktok','facebook')),
                name TEXT NOT NULL,
                external_id TEXT NOT NULL DEFAULT '',
                google_sub TEXT NOT NULL DEFAULT '',
                google_email TEXT NOT NULL DEFAULT '',
                folder_path TEXT NOT NULL DEFAULT '',
                language TEXT NOT NULL DEFAULT '',
                auto_enabled INTEGER NOT NULL DEFAULT 1,
                auto_interval_minutes INTEGER NOT NULL DEFAULT 10,
                auto_mode TEXT NOT NULL DEFAULT '',
                secret_enc TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS video_folders (
                id TEXT PRIMARY KEY,
                path TEXT NOT NULL UNIQUE,
                last_scanned_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS auto_loop_state (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                enabled INTEGER NOT NULL DEFAULT 0,
                sleep_minutes INTEGER NOT NULL DEFAULT 120,
                last_run_at TEXT NOT NULL DEFAULT '',
                next_run_at TEXT NOT NULL DEFAULT '',
                last_summary TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS videos (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                duration REAL,
                width INTEGER,
                height INTEGER,
                title TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '',
                thumbnail_path TEXT NOT NULL DEFAULT '',
                publish_md_path TEXT NOT NULL DEFAULT '',
                source_folder_id TEXT NOT NULL DEFAULT '',
                folder_path TEXT NOT NULL DEFAULT '',
                video_files_json TEXT NOT NULL DEFAULT '[]',
                title_options_json TEXT NOT NULL DEFAULT '[]',
                thumbnail_files_json TEXT NOT NULL DEFAULT '[]',
                language TEXT NOT NULL DEFAULT '',
                archived INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL REFERENCES videos(id),
                selected_video_path TEXT NOT NULL DEFAULT '',
                selected_thumbnail_path TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '',
                scheduled_at TEXT NOT NULL,
                publish_at TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS job_targets (
                id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                account_id TEXT NOT NULL REFERENCES accounts(id),
                platform TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                external_id TEXT NOT NULL DEFAULT '',
                result_url TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(job_id, account_id)
            );

            CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(status, scheduled_at);
            CREATE INDEX IF NOT EXISTS idx_targets_job ON job_targets(job_id);
            CREATE INDEX IF NOT EXISTS idx_targets_status_updated ON job_targets(status, updated_at);
            CREATE INDEX IF NOT EXISTS idx_videos_created ON videos(created_at DESC);
            """
        )
        _ensure_column(conn, "accounts", "google_sub", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "accounts", "google_email", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "accounts", "folder_path", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "accounts", "language", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "accounts", "auto_enabled", "INTEGER NOT NULL DEFAULT 1")
        _ensure_column(conn, "accounts", "auto_interval_minutes", "INTEGER NOT NULL DEFAULT 10")
        _ensure_column(conn, "accounts", "auto_mode", "TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "INSERT OR IGNORE INTO auto_loop_state(id, enabled, sleep_minutes, updated_at) VALUES(1, 0, 120, ?)",
            (utc_now(),),
        )
        _ensure_column(conn, "videos", "thumbnail_path", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "videos", "publish_md_path", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "videos", "source_folder_id", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "videos", "folder_path", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "videos", "video_files_json", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_column(conn, "videos", "title_options_json", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_column(conn, "videos", "thumbnail_files_json", "TEXT NOT NULL DEFAULT '[]'")
        _ensure_column(conn, "videos", "language", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "videos", "archived", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "jobs", "selected_video_path", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "jobs", "selected_thumbnail_path", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "jobs", "tags", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "jobs", "publish_at", "TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_accounts_google ON accounts(platform, google_sub)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_videos_source_folder ON videos(source_folder_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_videos_path ON videos(path)"
        )


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, ddl: str) -> None:
    """Add a column to an existing database without losing local data."""
    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

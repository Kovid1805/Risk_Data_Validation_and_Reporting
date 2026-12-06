"""Schema migration tracking for SQLite database versions."""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

SQL_DIR = Path(__file__).resolve().parent / "sql"

MIGRATIONS: list[tuple[str, str]] = [
    ("001_initial_schema", "Core dimensions, staging, fact, dq_check_results"),
    ("002_phase1_real_data_fx_quarantine", "load_runs, fx_rates, quarantine_positions, DQ11"),
    ("003_phase2_exceptions_publish_rules_limits", "exceptions, exception_history, report_publications, dq_rules, dated limits"),
    ("004_phase3_auth_jobs_migrations", "users, pipeline_jobs, schema_migrations"),
]


def ensure_migrations_applied(conn: sqlite3.Connection) -> list[str]:
    """Ensure schema_migrations table exists and record applied baseline versions."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version     TEXT PRIMARY KEY,
            description TEXT NOT NULL,
            applied_at  TEXT NOT NULL
        );
        """
    )
    existing = {
        r[0]
        for r in conn.execute("SELECT version FROM schema_migrations;").fetchall()
    }
    now_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    newly_applied: list[str] = []
    for ver, desc in MIGRATIONS:
        if ver not in existing:
            conn.execute(
                "INSERT INTO schema_migrations (version, description, applied_at) VALUES (?, ?, ?);",
                (ver, desc, now_ts),
            )
            newly_applied.append(ver)
    conn.commit()
    return newly_applied

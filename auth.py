"""Authentication and RBAC utilities (bcrypt password hashing + HS256 JWT).

Roles:
  - Viewer: Read-only access to dashboards, DQ drill-downs, trends, and exports.
  - Analyst: Viewer + file upload, inbox scan, pipeline run, exception actions, clean publish.
  - Admin: Analyst + publish with CRITICAL waivers, edit dq_rules, thresholds, and limits.
"""

from __future__ import annotations

import datetime as dt
import os
import secrets
import sqlite3
from typing import Any

import bcrypt
import jwt

ROLE_RANK: dict[str, int] = {
    "Viewer": 1,
    "Analyst": 2,
    "Admin": 3,
}

COOKIE_NAME = "riskops_token"
_EPHEMERAL_SECRET = secrets.token_urlsafe(32)


def get_jwt_secret() -> str:
    """Read AUTH_SECRET from environment or fall back to process-local secret."""
    return os.environ.get("AUTH_SECRET") or _EPHEMERAL_SECRET


def hash_password(plain: str) -> str:
    """Hash a plaintext password using bcrypt."""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """Verify plaintext password against stored bcrypt hash."""
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except Exception:
        return False


def create_access_token(username: str, role: str, expires_hours: int = 12) -> str:
    """Issue a signed HS256 JWT token for the authenticated user."""
    now = dt.datetime.now(dt.timezone.utc)
    payload = {
        "sub": username,
        "role": role,
        "iat": int(now.timestamp()),
        "exp": int((now + dt.timedelta(hours=expires_hours)).timestamp()),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm="HS256")


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and validate a signed HS256 JWT token."""
    return jwt.decode(token, get_jwt_secret(), algorithms=["HS256"])


def seed_default_users(conn: sqlite3.Connection) -> None:
    """Seed initial RBAC users if the users table is empty.

    Passwords are read from ADMIN_PASSWORD, ANALYST_PASSWORD, VIEWER_PASSWORD
    environment variables (falling back to local dev credentials only when unset).
    """
    cnt = conn.execute("SELECT COUNT(*) FROM users;").fetchone()[0]
    if cnt > 0:
        return

    now_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    defaults = [
        ("admin", os.environ.get("ADMIN_PASSWORD", "Admin!Risk2026"), "Admin"),
        ("analyst", os.environ.get("ANALYST_PASSWORD", "Analyst!Risk2026"), "Analyst"),
        ("viewer", os.environ.get("VIEWER_PASSWORD", "Viewer!Risk2026"), "Viewer"),
    ]
    for username, raw_pw, role in defaults:
        conn.execute(
            """
            INSERT OR IGNORE INTO users (username, password_hash, role, active, created_at)
            VALUES (?, ?, ?, 1, ?);
            """,
            (username, hash_password(raw_pw), role, now_ts),
        )
    conn.commit()

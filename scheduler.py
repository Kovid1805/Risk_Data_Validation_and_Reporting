"""Scheduled automation, data freshness monitoring, alerts, and daily digest.

Uses APScheduler for daily EOD runs and watched inbox/ file arrival triggers.
Configured via environment variables (.env). Alerts dispatch via SMTP email and
Slack/Teams incoming webhooks on CRITICAL DQ failures, limit BREACHes, or missed
freshness cutoffs.
"""

from __future__ import annotations

import datetime as dt
import os
import smtplib
import sqlite3
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import httpx
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from dotenv import load_dotenv

from ingest import DEFAULT_INBOX_DIR, scan_inbox_folder
from run_pipeline import run_pipeline

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent


def get_scheduler_settings() -> dict[str, Any]:
    """Load scheduler and alerting configuration from environment variables."""
    return {
        "db_path": os.environ.get("RISK_DB_PATH", str(BASE_DIR / "risk_data.db")),
        "export_dir": os.environ.get("RISK_EXPORT_DIR", str(BASE_DIR / "reports")),
        "inbox_dir": os.environ.get("RISK_INBOX_DIR", str(DEFAULT_INBOX_DIR)),
        "daily_run_cron": os.environ.get("DAILY_RUN_CRON", "0 18 * * 1-5"),
        "inbox_poll_seconds": int(os.environ.get("INBOX_POLL_SECONDS", "30")),
        "freshness_cutoff_utc": os.environ.get("FRESHNESS_CUTOFF_UTC", "19:00"),
        "smtp_host": os.environ.get("SMTP_HOST", ""),
        "smtp_port": int(os.environ.get("SMTP_PORT", "587")),
        "smtp_user": os.environ.get("SMTP_USER", ""),
        "smtp_password": os.environ.get("SMTP_PASSWORD", ""),
        "alert_email_from": os.environ.get("ALERT_EMAIL_FROM", "riskops@example.com"),
        "alert_email_to": [e.strip() for e in os.environ.get("ALERT_EMAIL_TO", "").split(",") if e.strip()],
        "webhook_url": os.environ.get("ALERT_WEBHOOK_URL", ""),
    }


def send_email_alert(
    subject: str,
    body: str,
    settings: dict[str, Any] | None = None,
) -> bool:
    """Send an email alert via SMTP if configured; returns True when sent."""
    cfg = settings or get_scheduler_settings()
    if not cfg["smtp_host"] or not cfg["alert_email_to"]:
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg["alert_email_from"]
    msg["To"] = ", ".join(cfg["alert_email_to"])
    msg.set_content(body)

    with smtplib.SMTP(cfg["smtp_host"], cfg["smtp_port"], timeout=10) as server:
        if cfg["smtp_user"] and cfg["smtp_password"]:
            server.starttls()
            server.login(cfg["smtp_user"], cfg["smtp_password"])
        server.send_message(msg)
    return True


def send_webhook_alert(
    title: str,
    body: str,
    settings: dict[str, Any] | None = None,
) -> bool:
    """Send a Slack/Teams compatible JSON webhook notification."""
    cfg = settings or get_scheduler_settings()
    if not cfg["webhook_url"]:
        return False

    payload = {
        "text": f"*{title}*\n{body}",
        "title": title,
    }
    resp = httpx.post(cfg["webhook_url"], json=payload, timeout=10.0)
    resp.raise_for_status()
    return True


def check_data_freshness(
    db_path: str | Path,
    now_utc: dt.datetime | None = None,
    cutoff_hhmm: str = "19:00",
) -> dict[str, Any]:
    """Verify whether a positions load arrived on the current weekday by cutoff."""
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    if now.weekday() >= 5:
        return {"status": "SKIPPED_WEEKEND", "overdue": False, "date": now.date().isoformat()}

    hour, minute = (int(x) for x in cutoff_hhmm.split(":"))
    cutoff_dt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    today_str = now.date().isoformat()

    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            """
            SELECT COUNT(*)
            FROM load_runs
            WHERE dataset_type IN ('positions', 'demo')
              AND SUBSTR(loaded_at, 1, 10) = ?;
            """,
            (today_str,),
        ).fetchone()
        loaded_today = int(row[0]) > 0 if row else False
    finally:
        conn.close()

    overdue = (not loaded_today) and (now >= cutoff_dt)
    return {
        "status": "OVERDUE" if overdue else ("FRESH" if loaded_today else "PENDING"),
        "overdue": overdue,
        "loaded_today": loaded_today,
        "date": today_str,
        "cutoff_utc": cutoff_hhmm,
    }


def evaluate_and_send_alerts(
    db_path: str | Path,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Check latest run for CRITICAL DQ failures or limit BREACHes and dispatch alerts."""
    cfg = settings or get_scheduler_settings()
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        run_row = conn.execute(
            "SELECT run_id, run_timestamp FROM dq_check_results ORDER BY run_timestamp DESC LIMIT 1;"
        ).fetchone()
        if not run_row:
            return {"alerted": False, "reason": "no_runs"}

        run_id = run_row["run_id"]
        crit_fails = conn.execute(
            """
            SELECT check_id, check_name, failed_row_count
            FROM dq_check_results
            WHERE run_id = ? AND status = 'FAIL' AND severity = 'CRITICAL';
            """,
            (run_id,),
        ).fetchall()

        breaches = conn.execute(
            """
            SELECT product_id, product_name, utilization_pct
            FROM v_limit_utilization
            WHERE limit_status = 'BREACH';
            """
        ).fetchall()
    finally:
        conn.close()

    if not crit_fails and not breaches:
        return {"alerted": False, "critical_fails": 0, "limit_breaches": 0}

    lines = [f"Run ID: {run_id}"]
    if crit_fails:
        lines.append("CRITICAL DQ Failures:")
        for cf in crit_fails:
            lines.append(f"  - {cf['check_id']} ({cf['check_name']}): {cf['failed_row_count']} failed rows")
    if breaches:
        lines.append("Limit Breaches:")
        for br in breaches:
            lines.append(f"  - {br['product_id']} ({br['product_name']}): {br['utilization_pct']:.2f}% utilization")

    body = "\n".join(lines)
    title = f"[RiskOps ALERT] {len(crit_fails)} Critical DQ / {len(breaches)} Limit Breaches"
    email_sent = send_email_alert(title, body, cfg)
    webhook_sent = send_webhook_alert(title, body, cfg)
    return {
        "alerted": True,
        "critical_fails": len(crit_fails),
        "limit_breaches": len(breaches),
        "email_sent": email_sent,
        "webhook_sent": webhook_sent,
        "message": body,
    }


def build_daily_digest(db_path: str | Path) -> str:
    """Compile a concise plain-text daily risk operations digest from SQL views."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        run_row = conn.execute(
            "SELECT run_id, run_timestamp FROM dq_check_results ORDER BY run_timestamp DESC LIMIT 1;"
        ).fetchone()
        run_id = run_row["run_id"] if run_row else "N/A"
        pass_cnt = 0
        fail_cnt = 0
        if run_row:
            agg = conn.execute(
                """
                SELECT
                    SUM(CASE WHEN status = 'PASS' THEN 1 ELSE 0 END) AS p,
                    SUM(CASE WHEN status = 'FAIL' THEN 1 ELSE 0 END) AS f
                FROM dq_check_results WHERE run_id = ?;
                """,
                (run_id,),
            ).fetchone()
            pass_cnt = int(agg["p"] or 0)
            fail_cnt = int(agg["f"] or 0)

        pub = conn.execute(
            "SELECT publish_status FROM report_publications WHERE run_id = ? LIMIT 1;",
            (run_id,),
        ).fetchone()
        pub_status = pub["publish_status"] if pub else "DRAFT"

        exp_row = conn.execute(
            """
            SELECT MAX(as_of_date) AS dt, ROUND(COALESCE(SUM(exposure_base), 0.0), 2) AS tot
            FROM fact_positions
            WHERE as_of_date = (SELECT MAX(as_of_date) FROM fact_positions);
            """
        ).fetchone()
        open_exc = conn.execute(
            "SELECT COUNT(*) FROM exceptions WHERE status IN ('OPEN', 'ACKNOWLEDGED');"
        ).fetchone()[0]
        breach_cnt = conn.execute(
            "SELECT COUNT(*) FROM v_limit_utilization WHERE limit_status = 'BREACH';"
        ).fetchone()[0]
    finally:
        conn.close()

    return (
        f"RiskOps Daily Digest\n"
        f"Latest As-Of Date : {exp_row['dt'] or 'N/A'}\n"
        f"Latest Run ID     : {run_id}\n"
        f"Publish Status    : {pub_status}\n"
        f"Base Exposure     : ${float(exp_row['tot'] or 0.0):,.2f}\n"
        f"DQ Checks         : {pass_cnt} PASS / {fail_cnt} FAIL\n"
        f"Open Exceptions   : {open_exc}\n"
        f"Limit Breaches    : {breach_cnt}\n"
    )


def send_daily_digest(db_path: str | Path, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = settings or get_scheduler_settings()
    digest = build_daily_digest(db_path)
    email_sent = send_email_alert("[RiskOps Daily Digest]", digest, cfg)
    webhook_sent = send_webhook_alert("RiskOps Daily Digest", digest, cfg)
    return {"digest": digest, "email_sent": email_sent, "webhook_sent": webhook_sent}


def run_inbox_arrival_job(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Poll inbox/ and trigger the SQL validation pipeline whenever new files arrive."""
    cfg = settings or get_scheduler_settings()
    conn = sqlite3.connect(cfg["db_path"])
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        files = scan_inbox_folder(conn, inbox_dir=Path(cfg["inbox_dir"]))
    finally:
        conn.close()

    loaded = sum(1 for f in files if f.get("status") == "loaded")
    if loaded > 0:
        run_pipeline(db_path=cfg["db_path"], export_dir=cfg["export_dir"], skip_load=True)
        alert_res = evaluate_and_send_alerts(cfg["db_path"], cfg)
        return {"loaded_files": loaded, "alert_result": alert_res}
    return {"loaded_files": 0}


def run_daily_job(settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute scheduled daily validation, freshness check, alerts, and digest."""
    cfg = settings or get_scheduler_settings()
    freshness = check_data_freshness(cfg["db_path"], cutoff_hhmm=cfg["freshness_cutoff_utc"])
    if freshness.get("overdue"):
        send_email_alert("[RiskOps FRESHNESS ALERT]", f"Missing position feed by {cfg['freshness_cutoff_utc']} UTC", cfg)
        send_webhook_alert("RiskOps Freshness Alert", f"Missing position feed by {cfg['freshness_cutoff_utc']} UTC", cfg)

    exit_code = run_pipeline(db_path=cfg["db_path"], export_dir=cfg["export_dir"], skip_load=True)
    alert_res = evaluate_and_send_alerts(cfg["db_path"], cfg)
    digest_res = send_daily_digest(cfg["db_path"], cfg)
    return {"exit_code": exit_code, "freshness": freshness, "alerts": alert_res, "digest": digest_res}


def create_scheduler(settings: dict[str, Any] | None = None) -> BackgroundScheduler:
    """Create and configure the APScheduler BackgroundScheduler instance."""
    cfg = settings or get_scheduler_settings()
    scheduler = BackgroundScheduler(timezone="UTC")

    minute, hour, dom, month, dow = cfg["daily_run_cron"].split()
    scheduler.add_job(
        run_daily_job,
        CronTrigger(minute=minute, hour=hour, day=dom, month=month, day_of_week=dow, timezone="UTC"),
        kwargs={"settings": cfg},
        id="daily_risk_pipeline",
        replace_existing=True,
    )
    scheduler.add_job(
        run_inbox_arrival_job,
        IntervalTrigger(seconds=cfg["inbox_poll_seconds"]),
        kwargs={"settings": cfg},
        id="inbox_file_watcher",
        replace_existing=True,
    )
    return scheduler


if __name__ == "__main__":
    import time

    sched = create_scheduler()
    sched.start()
    print("RiskOps APScheduler started (Ctrl+C to stop)...")
    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        sched.shutdown()

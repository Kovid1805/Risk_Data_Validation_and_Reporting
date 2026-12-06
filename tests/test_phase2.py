"""Tests for Phase 2 features: exceptions, publish gate, dq_rules, scheduler, trends, and limits."""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from unittest.mock import MagicMock, patch

import openpyxl
import pytest
from fastapi.testclient import TestClient

import scheduler
from app import create_app
from run_pipeline import run_pipeline


@pytest.fixture()
def dirty_client(tmp_path: Path) -> tuple[TestClient, Path, Path]:
    db_file = tmp_path / "phase2.db"
    export_dir = tmp_path / "reports"
    run_pipeline(db_path=str(db_file), export_dir=str(export_dir), rows=2_000, clean_data=False)
    app = create_app(db_path=db_file, export_dir=export_dir, demo_mode=True)
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "admin", "password": "Admin!Risk2026"}).status_code == 200
    return client, db_file, export_dir


def test_exception_lifecycle_and_history(dirty_client):
    client, _, _ = dirty_client
    excs = client.get("/api/exceptions").json()["exceptions"]
    assert len(excs) > 0
    dq01_exc = next(e for e in excs if e["check_id"] == "DQ01")
    eid = dq01_exc["exception_id"]
    assert dq01_exc["status"] == "OPEN"

    r1 = client.post(
        f"/api/exceptions/{eid}/action",
        json={"action": "acknowledge", "owner": "alice", "comment": "Investigating upstream feed", "changed_by": "alice"},
    )
    assert r1.status_code == 200
    assert r1.json()["exception"]["status"] == "ACKNOWLEDGED"

    r_bad_waive = client.post(f"/api/exceptions/{eid}/action", json={"action": "waive", "changed_by": "admin"})
    assert r_bad_waive.status_code == 400

    r2 = client.post(
        f"/api/exceptions/{eid}/action",
        json={
            "action": "waive",
            "owner": "alice",
            "waiver_reason": "Quarantined cleanly",
            "waiver_expiry": "2026-12-31",
            "changed_by": "admin",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["exception"]["status"] == "WAIVED"

    hist = client.get(f"/api/exceptions/{eid}/history").json()["history"]
    assert [h["new_status"] for h in hist] == ["WAIVED", "ACKNOWLEDGED", "OPEN"]


def test_publish_gate_requires_admin_and_reason_on_critical_fail(dirty_client):
    client, db_file, export_dir = dirty_client
    dash = client.get("/api/dashboard").json()
    run_id = dash["filters"]["run_id"]
    assert dash["publication"]["publish_status"] == "DRAFT"

    # Analyst cannot publish on CRITICAL failure
    analyst_client = TestClient(client.app)
    analyst_client.post("/api/auth/login", json={"username": "analyst", "password": "Analyst!Risk2026"})
    r_unauth = analyst_client.post(
        "/api/publish",
        json={"run_id": run_id, "approval_reason": "Trying anyway"},
    )
    assert r_unauth.status_code == 403

    # Admin without reason cannot publish on CRITICAL failure
    r_no_reason = client.post(
        "/api/publish",
        json={"run_id": run_id, "approval_reason": ""},
    )
    assert r_no_reason.status_code == 400

    # Admin with reason publishes as PUBLISHED_WITH_WAIVERS and updates Excel Summary
    r_ok = client.post(
        "/api/publish",
        json={"run_id": run_id, "approval_reason": "Defects quarantined"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["publication"]["publish_status"] == "PUBLISHED_WITH_WAIVERS"

    wb = openpyxl.load_workbook(export_dir / "risk_report.xlsx")
    summary_ws = wb["Summary"]
    headers = [c.value for c in summary_ws[1]]
    values = [c.value for c in summary_ws[2]]
    row_dict = dict(zip(headers, values))
    assert row_dict["publish_status"] == "PUBLISHED_WITH_WAIVERS"


def test_dq_rules_config_version_and_product_dod_override(dirty_client):
    client, _, _ = dirty_client
    admin_data = client.get("/api/admin/rules").json()
    v1 = admin_data["config"]["config_version"]

    upd = client.put(
        "/api/admin/rules/DQ01",
        json={"enabled": False, "severity": "CRITICAL", "threshold_value": None},
    )
    assert upd.status_code == 200
    assert upd.json()["config_version"] == v1 + 1

    client.post("/api/pipeline/run", json={"threshold": 10.0, "generate_demo": False})
    dash = client.get("/api/dashboard").json()
    dq01 = next(r for r in dash["dq_results"] if r["check_id"] == "DQ01")
    assert dq01["status"] == "PASS"
    assert dq01["config_version"] == v1 + 1

    client.put("/api/admin/product-thresholds/PRD-005", json={"dod_threshold_pct": 50.0})
    dash2 = client.get("/api/dashboard").json()
    prd5 = next(r for r in dash2["dod_change"] if r["product_id"] == "PRD-005")
    assert prd5["threshold_pct"] == 50.0
    assert prd5["move_status"] == "OK"


def test_effective_dated_and_counterparty_limits_and_trends_compare(dirty_client):
    client, _, _ = dirty_client
    dates = client.get("/api/metadata").json()["dates"]
    latest = dates[0]
    earlier = dates[1]
    assert client.post(
        "/api/admin/risk-limits",
        json={"entity_id": "PRD-001", "limit_amount": 1.0, "effective_from": latest, "effective_to": None},
    ).status_code == 200

    assert client.post(
        "/api/admin/counterparty-limits",
        json={"entity_id": "CP-001", "limit_amount": 1.0, "effective_from": "1900-01-01"},
    ).status_code == 200

    dash = client.get("/api/dashboard").json()
    prd1_lim = next(l for l in dash["limit_utilization"] if l["product_id"] == "PRD-001")
    assert prd1_lim["limit_status"] == "BREACH"
    cp1_lim = next(l for l in dash["counterparty_limit_utilization"] if l["counterparty_id"] == "CP-001")
    assert cp1_lim["limit_status"] == "BREACH"

    trends = client.get("/api/dq-trends").json()
    assert len(trends["history"]) >= 1
    assert len(trends["check_trends"]) == 11

    cmp_res = client.get(f"/api/compare-dates?date_a={earlier}&date_b={latest}").json()
    assert cmp_res["date_a"] == earlier
    assert cmp_res["date_b"] == latest
    assert len(cmp_res["rows"]) > 0


def test_scheduler_freshness_alerts_and_digest(dirty_client):
    _, db_file, export_dir = dirty_client

    now_today = dt.datetime.now(dt.timezone.utc)
    if now_today.weekday() < 5:
        fresh = scheduler.check_data_freshness(db_file, now_utc=now_today, cutoff_hhmm="23:59")
        assert fresh["loaded_today"] is True

    future_monday = dt.datetime(2027, 1, 4, 20, 0, tzinfo=dt.timezone.utc)
    overdue = scheduler.check_data_freshness(db_file, now_utc=future_monday, cutoff_hhmm="19:00")
    assert overdue["overdue"] is True

    cfg = {
        "db_path": str(db_file),
        "export_dir": str(export_dir),
        "inbox_dir": str(db_file.parent / "inbox"),
        "daily_run_cron": "0 18 * * 1-5",
        "inbox_poll_seconds": 30,
        "freshness_cutoff_utc": "19:00",
        "smtp_host": "smtp.example.local",
        "smtp_port": 587,
        "smtp_user": "",
        "smtp_password": "",
        "alert_email_from": "risk@example.local",
        "alert_email_to": ["ops@example.local"],
        "webhook_url": "https://hooks.example.local/risk",
    }

    with patch("scheduler.smtplib.SMTP") as mock_smtp, patch("scheduler.httpx.post") as mock_post:
        mock_post.return_value = MagicMock(status_code=200)
        res = scheduler.evaluate_and_send_alerts(db_file, cfg)
        assert res["alerted"] is True
        assert res["email_sent"] is True
        assert res["webhook_sent"] is True
        assert mock_smtp.called
        assert mock_post.called

    digest = scheduler.build_daily_digest(db_file)
    assert "RiskOps Daily Digest" in digest
    assert "Publish Status" in digest

    sched = scheduler.create_scheduler(cfg)
    job_ids = {j.id for j in sched.get_jobs()}
    assert job_ids == {"daily_risk_pipeline", "inbox_file_watcher"}

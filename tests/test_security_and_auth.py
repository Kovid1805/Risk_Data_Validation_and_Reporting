"""Phase 3 tests: RBAC authentication, security hardening, rate limiting, jobs, /health, migrations."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app import create_app
from run_pipeline import run_pipeline


def _build_app(tmp_path: Path, rate_limit_max: int = 20):
    db_file = tmp_path / "sec.db"
    export_dir = tmp_path / "reports"
    run_pipeline(db_path=str(db_file), export_dir=str(export_dir), rows=1_500, clean_data=False)
    app = create_app(
        db_path=db_file,
        export_dir=export_dir,
        demo_mode=True,
        rate_limit_max=rate_limit_max,
        rate_limit_window=60,
    )
    return app, db_file


def test_rbac_viewer_analyst_admin_and_unauth(tmp_path: Path):
    app, _ = _build_app(tmp_path)
    anon = TestClient(app)
    assert anon.get("/api/dashboard").status_code == 401
    assert anon.post("/api/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401

    # Viewer is strictly read-only
    viewer = TestClient(app)
    assert viewer.post("/api/auth/login", json={"username": "viewer", "password": "Viewer!Risk2026"}).status_code == 200
    assert viewer.get("/api/dashboard").status_code == 200
    assert viewer.post("/api/pipeline/run", json={"generate_demo": False}).status_code == 403
    assert viewer.post(
        "/api/upload",
        data={"dataset_type": "products"},
        files={"file": ("p.csv", b"product_id,product_name,asset_class,currency\nP,N,Equities,USD\n", "text/csv")},
    ).status_code == 403
    assert viewer.put("/api/admin/rules/DQ01", json={"enabled": True, "severity": "CRITICAL"}).status_code == 403

    # Analyst cannot edit Admin rules
    analyst = TestClient(app)
    assert analyst.post("/api/auth/login", json={"username": "analyst", "password": "Analyst!Risk2026"}).status_code == 200
    assert analyst.put("/api/admin/rules/DQ01", json={"enabled": True, "severity": "CRITICAL"}).status_code == 403
    assert analyst.post("/api/pipeline/run", json={"generate_demo": False}).status_code == 200


def test_export_path_traversal_blocked_and_drilldown_capped_paginated(tmp_path: Path):
    app, _ = _build_app(tmp_path)
    client = TestClient(app)
    client.post("/api/auth/login", json={"username": "viewer", "password": "Viewer!Risk2026"})

    assert client.get("/api/export/..%2Frisk_data.db").status_code == 404
    assert client.get("/api/export/nonexistent.txt").status_code == 404

    # Capped page_size > 200 rejected by FastAPI validation
    assert client.get("/api/dq-drilldown/DQ01?page=1&page_size=201").status_code == 422

    p1 = client.get("/api/dq-drilldown/DQ01?page=1&page_size=12").json()
    p3 = client.get("/api/dq-drilldown/DQ01?page=3&page_size=12").json()
    assert p1["total_rows"] == 30
    assert p1["returned_count"] == 12
    assert p3["returned_count"] == 6


def test_rate_limiting_on_pipeline_run_and_upload(tmp_path: Path):
    app, _ = _build_app(tmp_path, rate_limit_max=2)
    client = TestClient(app)
    client.post("/api/auth/login", json={"username": "analyst", "password": "Analyst!Risk2026"})

    assert client.post("/api/pipeline/run", json={"generate_demo": False}).status_code == 200
    assert client.post("/api/pipeline/run", json={"generate_demo": False}).status_code == 200
    r3 = client.post("/api/pipeline/run", json={"generate_demo": False})
    assert r3.status_code == 429
    assert "Retry-After" in r3.headers


def test_background_job_polling_and_health_and_migrations(tmp_path: Path):
    app, db_file = _build_app(tmp_path)
    client = TestClient(app)
    client.post("/api/auth/login", json={"username": "analyst", "password": "Analyst!Risk2026"})

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["schema_version"] == "004_phase3_auth_jobs_migrations"

    conn = sqlite3.connect(str(db_file))
    migs = conn.execute("SELECT COUNT(*) FROM schema_migrations;").fetchone()[0]
    conn.close()
    assert migs == 4

    # Launch async background job and poll until completion
    job_resp = client.post("/api/pipeline/run", json={"generate_demo": False, "async_job": True})
    assert job_resp.status_code == 202
    job_id = job_resp.json()["job_id"]

    final_status = None
    for _ in range(40):
        poll = client.get(f"/api/jobs/{job_id}")
        assert poll.status_code == 200
        final_status = poll.json()["job"]["status"]
        if final_status in ("SUCCEEDED", "FAILED"):
            break
        time.sleep(0.1)
    assert final_status == "SUCCEEDED"


def test_ui_escapes_html_and_xss_payloads(tmp_path: Path):
    app, _ = _build_app(tmp_path)
    client = TestClient(app)
    client.post("/api/auth/login", json={"username": "analyst", "password": "Analyst!Risk2026"})

    excs = client.get("/api/exceptions").json()["exceptions"]
    eid = excs[0]["exception_id"]
    xss_comment = '<img src=x onerror="alert(1)"><script>xss()</script>'
    client.post(
        f"/api/exceptions/{eid}/action",
        json={"action": "acknowledge", "comment": xss_comment},
    )

    # Confirm frontend app.js escapes all innerHTML interpolations via esc()
    js_text = (Path(__file__).resolve().parent.parent / "static" / "app.js").read_text(encoding="utf-8")
    assert "const esc =" in js_text
    assert "${esc(h.comment)}" in js_text
    assert "${esc(r.details)}" in js_text

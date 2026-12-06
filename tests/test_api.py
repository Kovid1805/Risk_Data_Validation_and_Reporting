"""Integration tests for the FastAPI dashboard backend (app.py)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import create_app
from run_pipeline import run_pipeline


def _login(client: TestClient, username: str = "admin", password: str = "Admin!Risk2026") -> TestClient:
    resp = client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    return client


@pytest.fixture()
def demo_client(tmp_path: Path) -> TestClient:
    db_file = tmp_path / "test_demo.db"
    export_dir = tmp_path / "reports"
    run_pipeline(
        db_path=str(db_file),
        export_dir=str(export_dir),
        rows=2_000,
        clean_data=False,
    )
    app = create_app(db_path=db_file, export_dir=export_dir, demo_mode=True)
    return _login(TestClient(app))


@pytest.fixture()
def prod_client(tmp_path: Path) -> TestClient:
    db_file = tmp_path / "test_prod.db"
    export_dir = tmp_path / "reports_prod"
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir()
    app = create_app(db_path=db_file, export_dir=export_dir, demo_mode=False, inbox_dir=inbox_dir)
    return _login(TestClient(app))


def test_serves_dark_ui_index(demo_client: TestClient):
    resp = demo_client.get("/")
    assert resp.status_code == 200
    assert "Risk Data Validation" in resp.text
    assert "/static/styles.css" in resp.text
    assert "Synthetic demo data" in resp.text


def test_metadata_and_dashboard_filtering(demo_client: TestClient):
    meta = demo_client.get("/api/metadata").json()
    assert meta["demo_mode"] is True
    assert len(meta["dates"]) > 0
    assert "Equities" in meta["asset_classes"]

    dash_default = demo_client.get("/api/dashboard").json()
    assert dash_default["kpis"]["overall_dq_status"] == "FAIL"
    assert len(dash_default["dq_results"]) == 11
    assert len(dash_default["top_movers"]) <= 5
    assert "PRD-001" in dash_default["product_sparklines"]
    assert len(dash_default["reconciliation_bridge"]) >= 3

    dash_eq = demo_client.get("/api/dashboard?asset_class=Equities&threshold=1.0").json()
    assert dash_eq["filters"]["asset_class"] == "Equities"
    assert dash_eq["filters"]["threshold"] == 1.0
    assert all(r["asset_class"] == "Equities" for r in dash_eq["dod_change"])


def test_dq_drilldown_and_product_trend(demo_client: TestClient):
    drill = demo_client.get("/api/dq-drilldown/DQ01?page=1&page_size=10").json()
    assert drill["check_id"] == "DQ01"
    assert drill["returned_count"] == 10
    assert drill["total_rows"] == 30
    assert drill["total_pages"] == 3
    assert "missing_columns" in drill["columns"]

    trend = demo_client.get("/api/product-trend/PRD-001").json()
    assert trend["product_id"] == "PRD-001"
    assert len(trend["series"]) > 10


def test_demo_mode_gating_and_export_download(demo_client: TestClient, prod_client: TestClient):
    blocked = prod_client.post(
        "/api/pipeline/run",
        json={"rows": 1500, "threshold": 15.0, "clean_data": True, "generate_demo": True},
    )
    assert blocked.status_code == 403

    res = demo_client.post(
        "/api/pipeline/run",
        json={"rows": 1500, "threshold": 15.0, "clean_data": True, "generate_demo": True},
    )
    assert res.status_code == 200
    assert res.json()["exit_code"] == 0
    assert res.json()["overall_dq_status"] == "PASS"

    xlsx = demo_client.get("/api/export/risk_report.xlsx")
    assert xlsx.status_code == 200
    assert len(xlsx.content) > 1000

    bridge = demo_client.get("/api/export/reconciliation_bridge.csv")
    assert bridge.status_code == 200
    assert "UNEXPLAINED_VARIANCE" in bridge.text


def test_async_demo_generation_and_concurrent_polling(demo_client: TestClient):
    import time

    trigger = demo_client.post(
        "/api/pipeline/run",
        json={"rows": 5000, "threshold": 10.0, "clean_data": True, "generate_demo": True, "async_job": True},
    )
    assert trigger.status_code == 202
    job_id = trigger.json()["job_id"]

    status = None
    for _ in range(60):
        poll = demo_client.get(f"/api/jobs/{job_id}")
        assert poll.status_code == 200
        status = poll.json()["job"]["status"]
        if status in {"SUCCEEDED", "FAILED"}:
            break
        time.sleep(0.25)

    assert status == "SUCCEEDED"
    dash = demo_client.get("/api/dashboard")
    assert dash.status_code == 200
    assert dash.json()["kpis"]["overall_dq_status"] == "PASS"

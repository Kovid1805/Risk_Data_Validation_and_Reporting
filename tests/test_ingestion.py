"""Tests for Phase 1 ingestion: CSV/XLSX upload, mapping.yaml, inbox/, and idempotency."""

from __future__ import annotations

import io
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from app import create_app


def _make_client(tmp_path: Path) -> TestClient:
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    app = create_app(
        db_path=tmp_path / "ingest.db",
        export_dir=tmp_path / "reports",
        demo_mode=False,
        inbox_dir=inbox_dir,
    )
    client = TestClient(app)
    assert client.post("/api/auth/login", json={"username": "analyst", "password": "Analyst!Risk2026"}).status_code == 200
    return client


def test_upload_csv_and_xlsx_with_column_aliases_and_lineage(tmp_path: Path):
    client = _make_client(tmp_path)

    prod_csv = "prod_id,name,asset_type,ccy\nPRD-10,Euro Bond,Fixed Income,EUR\n"
    assert client.post(
        "/api/upload",
        data={"dataset_type": "products", "run_after": "false"},
        files={"file": ("products.csv", prod_csv.encode("utf-8"), "text/csv")},
    ).status_code == 200

    cpty_buf = io.BytesIO()
    pd.DataFrame([{"cpty_id": "CP-10", "legal_name": "Euro Bank", "credit_rating": "AA-", "country_code": "DE"}]).to_excel(
        cpty_buf, index=False
    )
    assert client.post(
        "/api/upload",
        data={"dataset_type": "counterparties", "run_after": "false"},
        files={"file": ("counterparties.xlsx", cpty_buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    ).status_code == 200

    lim_csv = "product_id,limit\nPRD-10,500000\n"
    assert client.post(
        "/api/upload",
        data={"dataset_type": "risk_limits", "run_after": "false"},
        files={"file": ("risk_limits.csv", lim_csv.encode("utf-8"), "text/csv")},
    ).status_code == 200

    fx_csv = "date,from_ccy,to_ccy,fx_rate\n2026-12-04,EUR,USD,1.20\n"
    assert client.post(
        "/api/upload",
        data={"dataset_type": "fx_rates", "run_after": "false"},
        files={"file": ("fx_rates.csv", fx_csv.encode("utf-8"), "text/csv")},
    ).status_code == 200

    pos_csv = "pos_id,cob_date,prod_id,cpty_id,notional,mv,exposure,ccy,status\nPOS-A,2026-12-04,PRD-10,CP-10,200,100,100,EUR,ACTIVE\n"
    resp = client.post(
        "/api/upload",
        data={"dataset_type": "positions", "run_after": "true", "threshold": "10"},
        files={"file": ("positions.csv", pos_csv.encode("utf-8"), "text/csv")},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["upload"]["status"] == "loaded"
    assert payload["pipeline_exit_code"] == 0

    dash = client.get("/api/dashboard").json()
    assert dash["kpis"]["total_exposure"] == 120.0
    assert len(dash["load_runs"]) == 5


def test_missing_columns_rejected_with_clear_message(tmp_path: Path):
    client = _make_client(tmp_path)
    bad_csv = "position_id,as_of_date\nPOS-1,2026-12-04\n"
    resp = client.post(
        "/api/upload",
        data={"dataset_type": "positions", "run_after": "false"},
        files={"file": ("bad_positions.csv", bad_csv.encode("utf-8"), "text/csv")},
    )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "Missing required columns" in detail
    assert "exposure" in detail


def test_idempotent_loads_per_as_of_date(tmp_path: Path):
    client = _make_client(tmp_path)
    for dtype, fname, body in [
        ("products", "products.csv", "product_id,product_name,asset_class,currency\nPRD-1,Swap,Equities,USD\n"),
        ("counterparties", "counterparties.csv", "counterparty_id,counterparty_name,rating,country\nCP-1,Bank,AA-,US\n"),
        ("risk_limits", "risk_limits.csv", "product_id,limit_amount\nPRD-1,1000\n"),
    ]:
        assert client.post("/api/upload", data={"dataset_type": dtype, "run_after": "false"}, files={"file": (fname, body.encode(), "text/csv")}).status_code == 200

    pos_v1 = "position_id,as_of_date,product_id,counterparty_id,notional,market_value,exposure,currency,status\nPOS-1,2026-12-04,PRD-1,CP-1,200,100,100,USD,ACTIVE\n"
    r1 = client.post("/api/upload", data={"dataset_type": "positions", "run_after": "true"}, files={"file": ("pos.csv", pos_v1.encode(), "text/csv")}).json()
    assert r1["upload"]["status"] == "loaded"

    r2 = client.post("/api/upload", data={"dataset_type": "positions", "run_after": "true"}, files={"file": ("pos.csv", pos_v1.encode(), "text/csv")}).json()
    assert r2["upload"]["status"] == "already_loaded"

    pos_v2 = "position_id,as_of_date,product_id,counterparty_id,notional,market_value,exposure,currency,status\nPOS-1,2026-12-04,PRD-1,CP-1,200,150,150,USD,ACTIVE\n"
    r3 = client.post("/api/upload", data={"dataset_type": "positions", "run_after": "true"}, files={"file": ("pos_v2.csv", pos_v2.encode(), "text/csv")}).json()
    assert r3["upload"]["status"] == "loaded"
    dash = client.get("/api/dashboard").json()
    assert dash["kpis"]["promoted_row_count"] == 1
    assert dash["kpis"]["total_exposure"] == 150.0


def test_inbox_scan_and_template_downloads(tmp_path: Path):
    client = _make_client(tmp_path)
    inbox_dir = tmp_path / "inbox"
    (inbox_dir / "products_feed.csv").write_text("product_id,product_name,asset_class,currency\nPRD-1,Swap,Equities,USD\n", encoding="utf-8")
    (inbox_dir / "counterparties_feed.csv").write_text("counterparty_id,counterparty_name,rating,country\nCP-1,Bank,AA-,US\n", encoding="utf-8")
    (inbox_dir / "risk_limits_feed.csv").write_text("product_id,limit_amount\nPRD-1,1000\n", encoding="utf-8")
    (inbox_dir / "positions_feed.csv").write_text(
        "position_id,as_of_date,product_id,counterparty_id,notional,market_value,exposure,currency,status\nPOS-1,2026-12-04,PRD-1,CP-1,200,100,100,USD,ACTIVE\n",
        encoding="utf-8",
    )

    scan_res = client.post("/api/inbox/scan").json()
    assert scan_res["loaded_count"] == 4
    assert scan_res["error_count"] == 0
    assert scan_res["pipeline_exit_code"] == 0
    assert (inbox_dir / "processed" / "positions_feed.csv").exists()

    tpl = client.get("/api/templates/positions.csv")
    assert tpl.status_code == 200
    assert "position_id,as_of_date,product_id" in tpl.text

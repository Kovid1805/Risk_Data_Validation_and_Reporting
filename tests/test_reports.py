"""Unit tests for SQL reporting views (05_views.sql) and report queries (04_reports.sql)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from run_pipeline import parse_named_sql

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SQL_DIR = PROJECT_ROOT / "sql"


@pytest.fixture()
def report_db() -> sqlite3.Connection:
    """Create an in-memory SQLite database with schema and reporting views."""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript((SQL_DIR / "01_schema.sql").read_text(encoding="utf-8"))
    conn.executescript((SQL_DIR / "05_views.sql").read_text(encoding="utf-8"))
    conn.execute(
        "UPDATE pipeline_config SET as_of_date = '2026-06-15', lookback_days = 120, dod_threshold_pct = 10.0, base_currency = 'USD' WHERE config_id = 1;"
    )
    conn.executemany(
        "INSERT INTO dim_product (product_id, product_name, asset_class, currency) VALUES (?, ?, ?, ?);",
        [
            ("PRD-1", "Equity Swap", "Equities", "USD"),
            ("PRD-2", "Bund Future", "Fixed Income", "EUR"),
            ("PRD-3", "GBP Forward", "FX", "GBP"),
            ("PRD-4", "Gold Future", "Commodities", "USD"),
            ("PRD-5", "Zero Start Swap", "Equities", "USD"),
            ("PRD-6", "Copper Future", "Commodities", "USD"),
        ],
    )
    conn.executemany(
        "INSERT INTO dim_counterparty (counterparty_id, counterparty_name, rating, country) VALUES (?, ?, ?, ?);",
        [(f"CP-{i}", f"Counterparty {i}", "AA-", "US") for i in range(1, 13)],
    )
    conn.commit()
    yield conn
    conn.close()


def _insert_facts(conn: sqlite3.Connection, rows_10: list[tuple]) -> None:
    """Insert validated facts using explicit columns (including exposure_base)."""
    conn.executemany(
        """
        INSERT INTO fact_positions (
            position_id, as_of_date, product_id, counterparty_id,
            notional, market_value, exposure, exposure_base, currency, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """,
        rows_10,
    )
    conn.commit()


def test_dod_change_first_day_zero_division_and_threshold(report_db):
    _insert_facts(
        report_db,
        [
            ("P1", "2026-06-11", "PRD-1", "CP-1", 200.0, 100.0, 100.0, 100.0, "USD", "ACTIVE"),
            ("P1", "2026-06-12", "PRD-1", "CP-1", 200.0, 120.0, 120.0, 120.0, "USD", "ACTIVE"),
            ("P2", "2026-06-11", "PRD-5", "CP-1", 100.0, 0.0, 0.0, 0.0, "USD", "ACTIVE"),
            ("P2", "2026-06-12", "PRD-5", "CP-1", 100.0, 50.0, 50.0, 50.0, "USD", "ACTIVE"),
        ],
    )
    rows = report_db.execute(
        """
        SELECT as_of_date, product_id, current_exposure, prior_exposure, abs_change, pct_change, move_status
        FROM v_dod_change
        ORDER BY product_id, as_of_date;
        """
    ).fetchall()

    assert rows == [
        ("2026-06-11", "PRD-1", 100.0, None, None, None, "OK"),
        ("2026-06-12", "PRD-1", 120.0, 100.0, 20.0, 20.0, "ALERT"),
        ("2026-06-11", "PRD-5", 0.0, None, None, None, "OK"),
        ("2026-06-12", "PRD-5", 50.0, 0.0, 50.0, None, "OK"),
    ]


def test_base_currency_reports_use_exposure_base(report_db):
    # 100 EUR converted at 1.15 USD/EUR -> 115.0 USD exposure_base
    report_db.execute("INSERT INTO risk_limits (product_id, limit_amount) VALUES ('PRD-2', 110.0);")
    _insert_facts(
        report_db,
        [
            ("P1", "2026-06-12", "PRD-2", "CP-1", 200.0, 100.0, 100.0, 115.0, "EUR", "ACTIVE"),
        ],
    )
    prod_row = report_db.execute(
        "SELECT native_exposure, total_exposure, base_currency FROM v_exposure_by_product_day;"
    ).fetchone()
    assert prod_row == (100.0, 115.0, "USD")

    lim_row = report_db.execute(
        "SELECT current_exposure, limit_status FROM v_limit_utilization WHERE product_id = 'PRD-2';"
    ).fetchone()
    assert lim_row == (115.0, "BREACH")


def test_limit_utilization_exact_boundaries(report_db):
    report_db.executemany(
        "INSERT INTO risk_limits (product_id, limit_amount) VALUES (?, ?);",
        [
            ("PRD-1", 100.0),
            ("PRD-2", 100.0),
            ("PRD-3", 100.0),
            ("PRD-4", 100.0),
        ],
    )
    _insert_facts(
        report_db,
        [
            ("P1", "2026-06-12", "PRD-1", "CP-1", 100.0, 80.0, 80.0, 80.0, "USD", "ACTIVE"),
            ("P2", "2026-06-12", "PRD-2", "CP-1", 100.0, 80.01, 80.01, 80.01, "EUR", "ACTIVE"),
            ("P3", "2026-06-12", "PRD-3", "CP-1", 100.0, 100.0, 100.0, 100.0, "GBP", "ACTIVE"),
            ("P4", "2026-06-12", "PRD-4", "CP-1", 100.0, 100.01, 100.01, 100.01, "USD", "ACTIVE"),
        ],
    )
    statuses = dict(
        report_db.execute(
            "SELECT product_id, limit_status FROM v_limit_utilization ORDER BY product_id;"
        ).fetchall()
    )
    assert statuses == {
        "PRD-1": "OK",
        "PRD-2": "WARNING",
        "PRD-3": "WARNING",
        "PRD-4": "BREACH",
    }


def test_top_movers_returns_top_5_for_latest_date(report_db):
    moves = [
        ("PRD-1", 100.0, 110.0),
        ("PRD-2", 100.0, 160.0),
        ("PRD-3", 100.0, 50.0),
        ("PRD-4", 100.0, 140.0),
        ("PRD-5", 100.0, 70.0),
        ("PRD-6", 100.0, 120.0),
    ]
    rows = []
    for idx, (pid, d1, d2) in enumerate(moves, start=1):
        rows.append((f"P-{idx}", "2026-06-11", pid, "CP-1", 200.0, d1, d1, d1, "USD", "ACTIVE"))
        rows.append((f"P-{idx}", "2026-06-12", pid, "CP-1", 200.0, d2, d2, d2, "USD", "ACTIVE"))
    _insert_facts(report_db, rows)

    top5 = report_db.execute(
        "SELECT mover_rank, product_id, abs_change FROM v_top_movers ORDER BY mover_rank;"
    ).fetchall()
    assert top5 == [
        (1, "PRD-2", 60.0),
        (2, "PRD-3", -50.0),
        (3, "PRD-4", 40.0),
        (4, "PRD-5", -30.0),
        (5, "PRD-6", 20.0),
    ]


def test_concentration_and_top_10_counterparties(report_db):
    rows = []
    for i in range(1, 13):
        exp = float(i * 10)
        rows.append((f"P-{i}", "2026-06-12", "PRD-1", f"CP-{i}", 200.0, exp, exp, exp, "USD", "ACTIVE"))
    _insert_facts(report_db, rows)

    top10 = report_db.execute(
        "SELECT concentration_rank, counterparty_id, total_exposure FROM v_top_10_counterparties ORDER BY concentration_rank;"
    ).fetchall()
    assert len(top10) == 10
    assert top10[0] == (1, "CP-12", 120.0)
    assert top10[-1] == (10, "CP-3", 30.0)

    prod_share = report_db.execute(
        "SELECT share_of_total_pct FROM v_concentration WHERE dimension_type = 'PRODUCT';"
    ).fetchall()
    assert prod_share == [(100.0,)]


def test_rolling_exposure_and_assetclass_matrix(report_db):
    rows = []
    for day_num, val in enumerate((10.0, 20.0, 30.0, 40.0, 50.0, 60.0), start=1):
        rows.append(("P1", f"2026-06-{day_num:02d}", "PRD-1", "CP-1", 100.0, val, val, val, "USD", "ACTIVE"))
    rows.append(("P2", "2026-06-06", "PRD-2", "CP-2", 100.0, 40.0, 40.0, 40.0, "EUR", "ACTIVE"))
    _insert_facts(report_db, rows)

    day6 = report_db.execute(
        "SELECT rolling_5d_avg, rolling_5d_max FROM v_rolling_exposure WHERE product_id = 'PRD-1' AND as_of_date = '2026-06-06';"
    ).fetchone()
    assert day6 == (40.0, 60.0)

    matrix = report_db.execute(
        "SELECT asset_class, usd_exposure, eur_exposure, total_exposure, share_of_total_pct FROM v_exposure_by_assetclass_currency ORDER BY asset_class;"
    ).fetchall()
    assert matrix == [
        ("Equities", 60.0, 0.0, 60.0, 60.0),
        ("Fixed Income", 0.0, 40.0, 40.0, 40.0),
    ]


def test_empty_tables_do_not_crash_views_or_report_queries(report_db):
    views = [
        "v_exposure_by_product_day",
        "v_dod_change",
        "v_top_movers",
        "v_limit_utilization",
        "v_concentration",
        "v_top_10_counterparties",
        "v_rolling_exposure",
        "v_exposure_by_assetclass_currency",
        "v_reconciliation_bridge",
    ]
    for view in views:
        assert report_db.execute(f"SELECT COUNT(*) FROM {view};").fetchone()[0] >= 0

    report_queries = parse_named_sql(SQL_DIR / "04_reports.sql")
    params = {"run_id": "RUN-EMPTY", "run_timestamp": "2026-06-15T00:00:00Z"}
    for name, sql in report_queries.items():
        if name.startswith("explain_"):
            continue
        bind = {}
        if ":run_id" in sql:
            bind = params
        elif ":date_a" in sql:
            bind = {"date_a": "2026-06-11", "date_b": "2026-06-12"}
        rows = report_db.execute(sql, bind).fetchall()
        if name == "rpt_summary":
            assert len(rows) == 1
        elif name == "rpt_reconciliation_bridge":
            assert len(rows) == 3  # STAGING_TOTAL, PROMOTED_CLEAN, UNEXPLAINED_VARIANCE
        else:
            assert rows == []

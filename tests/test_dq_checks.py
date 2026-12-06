"""Unit tests for SQL Data Quality checks (DQ01-DQ11), quarantine, and manifest alignment."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from generate_sample_data import load_sample_data_to_db
from run_pipeline import parse_named_sql

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SQL_DIR = PROJECT_ROOT / "sql"


@pytest.fixture()
def db_conn() -> sqlite3.Connection:
    """Create a fresh in-memory SQLite database with schema, dimensions, and FX rates."""
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript((SQL_DIR / "01_schema.sql").read_text(encoding="utf-8"))

    conn.execute(
        "UPDATE pipeline_config SET as_of_date = '2026-06-12', lookback_days = 120, dod_threshold_pct = 10.0, base_currency = 'USD' WHERE config_id = 1;"
    )
    conn.executemany(
        "INSERT INTO dim_product (product_id, product_name, asset_class, currency) VALUES (?, ?, ?, ?);",
        [
            ("PRD-1", "US Equity Swap", "Equities", "USD"),
            ("PRD-2", "Bund Future", "Fixed Income", "EUR"),
        ],
    )
    conn.executemany(
        "INSERT INTO dim_counterparty (counterparty_id, counterparty_name, rating, country) VALUES (?, ?, ?, ?);",
        [
            ("CP-1", "Alpha Bank", "AA-", "US"),
            ("CP-2", "Beta Capital", "A+", "GB"),
        ],
    )
    conn.executemany(
        "INSERT INTO risk_limits (product_id, limit_amount) VALUES (?, ?);",
        [("PRD-1", 1000.0), ("PRD-2", 1000.0)],
    )
    conn.executemany(
        "INSERT INTO fx_rates (as_of_date, from_currency, to_currency, rate) VALUES (?, ?, 'USD', ?);",
        [
            ("2026-06-08", "EUR", 1.10),
            ("2026-06-09", "EUR", 1.10),
            ("2026-06-10", "EUR", 1.10),
            ("2026-06-11", "EUR", 1.10),
            ("2026-06-12", "EUR", 1.10),
        ],
    )
    conn.commit()
    yield conn
    conn.close()


@pytest.fixture(scope="module")
def dq_sql() -> dict[str, str]:
    return parse_named_sql(SQL_DIR / "03_dq_checks.sql")


@pytest.fixture(scope="module")
def load_sql() -> dict[str, str]:
    return parse_named_sql(SQL_DIR / "02_load_staging.sql")


def _insert_stg(conn: sqlite3.Connection, rows_9: list[tuple]) -> None:
    conn.executemany(
        """
        INSERT INTO stg_positions (
            position_id, as_of_date, product_id, counterparty_id,
            notional, market_value, exposure, currency, status,
            load_id, source_row_number
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """,
        [r + ("TEST-LOAD", idx) for idx, r in enumerate(rows_9, start=1)],
    )
    conn.commit()


def _insert_clean_week(conn: sqlite3.Connection) -> None:
    rows = [
        ("POS-1", "2026-06-08", "PRD-1", "CP-1", 200.0, 100.0, 100.0, "USD", "ACTIVE"),
        ("POS-2", "2026-06-08", "PRD-2", "CP-2", 200.0, 100.0, 100.0, "EUR", "ACTIVE"),
        ("POS-1", "2026-06-09", "PRD-1", "CP-1", 200.0, 105.0, 105.0, "USD", "ACTIVE"),
        ("POS-2", "2026-06-09", "PRD-2", "CP-2", 200.0, 102.0, 102.0, "EUR", "ACTIVE"),
        ("POS-1", "2026-06-10", "PRD-1", "CP-1", 200.0, 103.0, 103.0, "USD", "ACTIVE"),
        ("POS-2", "2026-06-10", "PRD-2", "CP-2", 200.0, 101.0, 101.0, "EUR", "ACTIVE"),
        ("POS-1", "2026-06-11", "PRD-1", "CP-1", 200.0, 104.0, 104.0, "USD", "ACTIVE"),
        ("POS-2", "2026-06-11", "PRD-2", "CP-2", 200.0, 99.0, 99.0, "EUR", "ACTIVE"),
        ("POS-1", "2026-06-12", "PRD-1", "CP-1", 200.0, 106.0, 106.0, "USD", "ACTIVE"),
        ("POS-2", "2026-06-12", "PRD-2", "CP-2", 200.0, 100.0, 100.0, "EUR", "SETTLED"),
    ]
    _insert_stg(conn, rows)


def test_all_dq_checks_pass_on_clean_data(db_conn, dq_sql, load_sql):
    _insert_clean_week(db_conn)

    for check_id in [f"DQ{i:02d}" for i in range(1, 10)] + ["DQ11"]:
        rows = db_conn.execute(dq_sql[check_id]).fetchall()
        assert rows == [], f"{check_id} unexpectedly failed on clean data: {rows}"

    params = {"run_id": "RUN-CLEAN", "run_timestamp": "2026-06-12T12:00:00Z"}
    db_conn.execute(dq_sql["DQ_ROLLUP_PRE_PROMOTE"], params)
    db_conn.executescript(load_sql["promote_clean_positions"])
    db_conn.execute(dq_sql["DQ_ROLLUP_POST_PROMOTE"], params)

    dq10_rows = db_conn.execute(dq_sql["DQ10"]).fetchall()
    assert dq10_rows == []

    statuses = db_conn.execute(
        "SELECT check_id, status, failed_row_count FROM dq_check_results WHERE run_id = ? ORDER BY check_id;",
        ("RUN-CLEAN",),
    ).fetchall()
    assert len(statuses) == 11
    assert all(status == "PASS" and cnt == 0 for _, status, cnt in statuses)


def test_dq01_catches_nulls_and_blanks(db_conn, dq_sql):
    _insert_stg(
        db_conn,
        [
            (None, "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-2", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, None, "USD", "ACTIVE"),
            ("POS-3", "2026-06-12", "   ", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-4", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
        ],
    )
    rows = db_conn.execute(dq_sql["DQ01"]).fetchall()
    assert len(rows) == 3


def test_dq02_catches_duplicates_and_quarantines_conflicts(db_conn, dq_sql, load_sql):
    _insert_stg(
        db_conn,
        [
            ("POS-EXACT", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-EXACT", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-CONF", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-CONF", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 95.0, "USD", "ACTIVE"),
        ],
    )
    rows = db_conn.execute(dq_sql["DQ02"]).fetchall()
    assert len(rows) == 4
    dup_types = {r[1]: r[7] for r in rows}
    assert dup_types["POS-EXACT"] == "EXACT_DUPLICATE"
    assert dup_types["POS-CONF"] == "CONFLICTING_DUPLICATE"

    # Promotion: POS-EXACT promotes row 1 & quarantines row 2; POS-CONF quarantines BOTH copies
    db_conn.executescript(load_sql["promote_clean_positions"])
    fact_ids = db_conn.execute("SELECT position_id, source_row_number FROM fact_positions;").fetchall()
    assert fact_ids == [("POS-EXACT", 1)]

    quar_reasons = db_conn.execute(
        "SELECT position_id, reason_code FROM quarantine_positions ORDER BY source_row_number;"
    ).fetchall()
    assert quar_reasons == [
        ("POS-EXACT", "EXACT_DUPLICATE"),
        ("POS-CONF", "CONFLICTING_DUPLICATE"),
        ("POS-CONF", "CONFLICTING_DUPLICATE"),
    ]


def test_dq03_catches_negative_amounts(db_conn, dq_sql):
    _insert_stg(
        db_conn,
        [
            ("POS-1", "2026-06-12", "PRD-1", "CP-1", -10.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-2", "2026-06-12", "PRD-1", "CP-1", 100.0, -1.0, 50.0, "USD", "ACTIVE"),
            ("POS-3", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, -5.0, "USD", "ACTIVE"),
            ("POS-4", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
        ],
    )
    rows = db_conn.execute(dq_sql["DQ03"]).fetchall()
    assert len(rows) == 3


def test_dq04_catches_orphan_product_and_counterparty(db_conn, dq_sql):
    _insert_stg(
        db_conn,
        [
            ("POS-1", "2026-06-12", "PRD-999", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-2", "2026-06-12", "PRD-1", "CP-999", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-3", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
        ],
    )
    rows = db_conn.execute(dq_sql["DQ04"]).fetchall()
    assert len(rows) == 2
    assert {row[6] for row in rows} == {"ORPHAN_PRODUCT", "ORPHAN_COUNTERPARTY"}


def test_dq05_catches_missing_weekday_and_ignores_weekends(db_conn, dq_sql):
    _insert_stg(
        db_conn,
        [
            ("POS-1", "2026-06-05", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-1", "2026-06-08", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-1", "2026-06-10", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
        ],
    )
    rows = db_conn.execute(dq_sql["DQ05"]).fetchall()
    assert rows == [("2026-06-09", "Tuesday")]


def test_dq06_catches_stale_and_future_dates(db_conn, dq_sql):
    _insert_stg(
        db_conn,
        [
            ("POS-FUTURE", "2026-06-15", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-STALE", "2025-12-01", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
            ("POS-OK", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
        ],
    )
    rows = db_conn.execute(dq_sql["DQ06"]).fetchall()
    assert len(rows) == 2
    assert {row[6] for row in rows} == {"FUTURE_DATE", "STALE_DATE"}


def test_dq07_catches_3sigma_and_dod_jump_outliers(db_conn, dq_sql):
    rows = []
    for i in range(1, 13):
        rows.append((f"POS-{i}", "2026-06-11", "PRD-1", "CP-1", 200.0, 100.0, 100.0, "USD", "ACTIVE"))
        exp = 5000.0 if i == 12 else 100.0
        rows.append((f"POS-{i}", "2026-06-12", "PRD-1", "CP-1", 200.0, exp, exp, "USD", "ACTIVE"))
    _insert_stg(db_conn, rows)

    outliers = db_conn.execute(dq_sql["DQ07"]).fetchall()
    flagged_ids = {r[1] for r in outliers}
    assert "POS-12" in flagged_ids


def test_dq08_catches_invalid_currency_and_status(db_conn, dq_sql):
    _insert_stg(
        db_conn,
        [
            ("POS-1", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "ZZZ", "ACTIVE"),
            ("POS-2", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "BROKEN"),
            ("POS-3", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"),
        ],
    )
    rows = db_conn.execute(dq_sql["DQ08"]).fetchall()
    assert len(rows) == 2
    assert {row[1] for row in rows} == {"POS-1", "POS-2"}


def test_dq09_catches_completeness_drop_over_20_percent(db_conn, dq_sql):
    rows = []
    for d in ("2026-06-08", "2026-06-09", "2026-06-10", "2026-06-11", "2026-06-12"):
        for i in range(10):
            rows.append((f"POS-{i}", d, "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"))
    for i in range(7):
        rows.append((f"POS-{i}", "2026-06-15", "PRD-1", "CP-1", 100.0, 50.0, 50.0, "USD", "ACTIVE"))
    db_conn.execute("UPDATE pipeline_config SET as_of_date = '2026-06-15' WHERE config_id = 1;")
    _insert_stg(db_conn, rows)

    flagged = db_conn.execute(dq_sql["DQ09"]).fetchall()
    assert len(flagged) == 1
    assert flagged[0][0] == "2026-06-15"
    assert flagged[0][1] == 7


def test_dq10_reconciliation_bridge_unexplained_zero_and_tamper_detection(db_conn, dq_sql, load_sql):
    _insert_stg(
        db_conn,
        [
            ("POS-1", "2026-06-12", "PRD-1", "CP-1", 100.0, 50.0, 100.0, "USD", "ACTIVE"),
            ("POS-2", "2026-06-12", "PRD-999", "CP-1", 100.0, 50.0, 250.0, "USD", "ACTIVE"),
        ],
    )
    db_conn.executescript(load_sql["promote_clean_positions"])
    # Watertight bridge: staging (350) = fact (100) + quarantine (250) -> unexplained 0.00 -> PASS
    assert db_conn.execute(dq_sql["DQ10"]).fetchall() == []

    # Simulate tampered/dropped row in fact_positions -> DQ10 catches unexplained variance
    db_conn.execute("DELETE FROM fact_positions WHERE position_id = 'POS-1';")
    rows = db_conn.execute(dq_sql["DQ10"]).fetchall()
    assert len(rows) == 1
    assert rows[0][3] == 1     # unexplained_rows
    assert rows[0][7] == 100.0 # unexplained_exposure


def test_dq11_catches_missing_fx_rate_and_quarantines(db_conn, dq_sql, load_sql):
    _insert_stg(
        db_conn,
        [
            ("POS-1", "2026-06-12", "PRD-2", "CP-1", 100.0, 50.0, 100.0, "CHF", "ACTIVE"),
            ("POS-2", "2026-06-12", "PRD-2", "CP-1", 100.0, 50.0, 100.0, "EUR", "ACTIVE"),
        ],
    )
    missing_fx = db_conn.execute(dq_sql["DQ11"]).fetchall()
    assert len(missing_fx) == 1
    assert missing_fx[0][1] == "POS-1"

    db_conn.executescript(load_sql["promote_clean_positions"])
    quar = db_conn.execute("SELECT position_id, reason_code FROM quarantine_positions;").fetchall()
    assert quar == [("POS-1", "MISSING_FX_RATE")]


def test_generator_manifest_matches_exact_dq_counts(tmp_path: Path, dq_sql, load_sql):
    db_file = tmp_path / "manifest_test.db"
    manifest_file = tmp_path / "injected_issues.json"
    conn = sqlite3.connect(str(db_file))
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.executescript((SQL_DIR / "01_schema.sql").read_text(encoding="utf-8"))
        conn.executescript((SQL_DIR / "05_views.sql").read_text(encoding="utf-8"))
        load_sample_data_to_db(
            conn,
            target_rows=3_000,
            inject_issues=True,
            manifest_path=manifest_file,
        )
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))

        for cid in [f"DQ{i:02d}" for i in range(1, 10)] + ["DQ11"]:
            actual = len(conn.execute(dq_sql[cid]).fetchall())
            assert actual == manifest[cid], f"{cid}: expected {manifest[cid]}, got {actual}"

        conn.executescript(load_sql["promote_clean_positions"])
        assert conn.execute(dq_sql["DQ10"]).fetchall() == []

        unexplained = conn.execute(
            "SELECT row_count, native_exposure FROM v_reconciliation_bridge WHERE bridge_step = 'UNEXPLAINED_VARIANCE';"
        ).fetchone()
        assert unexplained == (0, 0.0)
    finally:
        conn.close()


def test_empty_tables_and_nulls_do_not_crash_queries(db_conn, dq_sql, load_sql):
    for check_id in [f"DQ{i:02d}" for i in range(1, 12)]:
        assert db_conn.execute(dq_sql[check_id]).fetchall() == []

    params = {"run_id": "RUN-EMPTY", "run_timestamp": "2026-06-12T00:00:00Z"}
    db_conn.execute(dq_sql["DQ_ROLLUP_PRE_PROMOTE"], params)
    db_conn.executescript(load_sql["promote_clean_positions"])
    db_conn.execute(dq_sql["DQ_ROLLUP_POST_PROMOTE"], params)

    rows = db_conn.execute(
        "SELECT check_id, status FROM dq_check_results WHERE run_id = ?;",
        ("RUN-EMPTY",),
    ).fetchall()
    assert len(rows) == 11
    assert all(status == "PASS" for _, status in rows)

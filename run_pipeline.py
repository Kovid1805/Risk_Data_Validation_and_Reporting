"""Thin Python runner for the Risk Data Validation and Reporting SQL pipeline.

All validation, promotion, quarantine routing, reconciliation, and analytical
reporting logic lives in sql/*.sql. This script orchestrates execution, logs
timing/results, and exports CSV and formatted Excel deliverables.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sqlite3
import sys
import time
import uuid
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from generate_sample_data import load_sample_data_to_db
from ingest import DEFAULT_INBOX_DIR, scan_inbox_folder
from logging_config import configure_json_logging
from migrations import ensure_migrations_applied

logger = configure_json_logging()


SQL_DIR = Path(__file__).resolve().parent / "sql"

HEADER_FILL = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
THIN_BORDER = Border(
    left=Side(style="thin", color="D9D9D9"),
    right=Side(style="thin", color="D9D9D9"),
    top=Side(style="thin", color="D9D9D9"),
    bottom=Side(style="thin", color="D9D9D9"),
)

RED_FILL = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
RED_FONT = Font(name="Calibri", size=10, bold=True, color="9C0006")
AMBER_FILL = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
AMBER_FONT = Font(name="Calibri", size=10, bold=True, color="9C6500")
GREEN_FILL = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
GREEN_FONT = Font(name="Calibri", size=10, bold=True, color="006100")

STATUS_STYLES: dict[str, tuple[PatternFill, Font]] = {
    "FAIL": (RED_FILL, RED_FONT),
    "BREACH": (RED_FILL, RED_FONT),
    "ALERT": (RED_FILL, RED_FONT),
    "WARNING": (AMBER_FILL, AMBER_FONT),
    "PASS": (GREEN_FILL, GREEN_FONT),
    "OK": (GREEN_FILL, GREEN_FONT),
}

STATUS_COLUMN_NAMES = {
    "status",
    "overall_dq_status",
    "limit_status",
    "move_status",
}


def parse_named_sql(sql_path: Path) -> dict[str, str]:
    """Parse `-- @name: <key>` sections from a .sql file into a dict."""
    content = sql_path.read_text(encoding="utf-8")
    pattern = re.compile(r"^--\s*@name:\s*(\S+)\s*$", re.MULTILINE)
    matches = list(pattern.finditer(content))
    queries: dict[str, str] = {}
    for idx, match in enumerate(matches):
        name = match.group(1)
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(content)
        body = content[start:end].strip()
        if body:
            queries[name] = body
    return queries


def query_to_dataframe(
    conn: sqlite3.Connection,
    sql: str,
    params: dict | None = None,
) -> pd.DataFrame:
    """Execute a SQL SELECT statement and return results as a DataFrame."""
    cur = conn.execute(sql, params or {})
    cols = [desc[0] for desc in cur.description] if cur.description else []
    rows = cur.fetchall()
    return pd.DataFrame(rows, columns=cols)


def _style_status_cell(cell, value: object) -> None:
    if value is None:
        return
    key = str(value).strip().upper()
    if key in STATUS_STYLES:
        fill, font = STATUS_STYLES[key]
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(horizontal="center", vertical="center")


def _apply_conditional_rules(ws, col_idx: int, max_row: int) -> None:
    if max_row < 2:
        return
    col_letter = get_column_letter(col_idx)
    cell_range = f"{col_letter}2:{col_letter}{max_row}"
    for token in ("FAIL", "BREACH", "ALERT"):
        ws.conditional_formatting.add(
            cell_range,
            CellIsRule(operator="equal", formula=[f'"{token}"'], fill=RED_FILL, font=RED_FONT),
        )
    ws.conditional_formatting.add(
        cell_range,
        CellIsRule(operator="equal", formula=['"WARNING"'], fill=AMBER_FILL, font=AMBER_FONT),
    )
    for token in ("PASS", "OK"):
        ws.conditional_formatting.add(
            cell_range,
            CellIsRule(operator="equal", formula=[f'"{token}"'], fill=GREEN_FILL, font=GREEN_FONT),
        )


def write_excel_workbook(
    sheets: list[tuple[str, pd.DataFrame]],
    output_path: Path,
) -> None:
    """Write formatted Excel workbook with frozen headers and status coloring."""
    wb = Workbook()
    wb.remove(wb.active)

    for sheet_name, df in sheets:
        ws = wb.create_sheet(title=sheet_name[:31])
        ws.freeze_panes = "A2"
        ws.views.sheetView[0].showGridLines = True

        headers = list(df.columns)
        ws.append(headers)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = HEADER_FILL
            cell.font = HEADER_FONT
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = THIN_BORDER
        ws.row_dimensions[1].height = 24

        for row_idx, row_vals in enumerate(df.itertuples(index=False, name=None), start=2):
            ws.append(list(row_vals))
            for col_idx, (col_name, val) in enumerate(zip(headers, row_vals), start=1):
                cell = ws.cell(row=row_idx, column=col_idx)
                cell.border = THIN_BORDER
                lower_name = col_name.lower()

                if lower_name in STATUS_COLUMN_NAMES:
                    _style_status_cell(cell, val)
                elif isinstance(val, (int, float)) and not pd.isna(val):
                    if "pct" in lower_name:
                        cell.number_format = "0.00"
                    elif any(
                        tok in lower_name
                        for tok in ("exposure", "notional", "market_value", "limit", "headroom", "change", "avg", "max")
                    ):
                        cell.number_format = "#,##0.00"
                    elif "count" in lower_name or "rank" in lower_name:
                        cell.number_format = "#,##0"

        max_row = ws.max_row
        for col_idx, col_name in enumerate(headers, start=1):
            if col_name.lower() in STATUS_COLUMN_NAMES:
                _apply_conditional_rules(ws, col_idx, max_row)

            max_len = len(str(col_name))
            sample_limit = min(max_row, 250)
            for r in range(2, sample_limit + 1):
                v = ws.cell(row=r, column=col_idx).value
                if v is not None:
                    max_len = max(max_len, len(str(v)))
            ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 4, 12), 48)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)


def run_pipeline(
    db_path: str,
    as_of_date: str | None = None,
    threshold: float = 10.0,
    base_currency: str = "USD",
    export_dir: str = "reports",
    rows: int = 100_000,
    clean_data: bool = False,
    skip_load: bool = False,
    scan_inbox: bool = False,
    inbox_dir: str | Path = DEFAULT_INBOX_DIR,
    manifest_path: str | Path | None = None,
    show_benchmark: bool = False,
) -> int:
    """Execute the full SQL-first QA & reporting pipeline; return 0 or 1."""
    t_start = time.perf_counter()
    timings: dict[str, float] = {}

    run_id = f"RUN-{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    run_timestamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    schema_sql = (SQL_DIR / "01_schema.sql").read_text(encoding="utf-8")
    load_queries = parse_named_sql(SQL_DIR / "02_load_staging.sql")
    dq_queries = parse_named_sql(SQL_DIR / "03_dq_checks.sql")
    report_queries = parse_named_sql(SQL_DIR / "04_reports.sql")
    views_sql = (SQL_DIR / "05_views.sql").read_text(encoding="utf-8")

    conn = sqlite3.connect(db_path, timeout=60.0)
    try:
        conn.execute("PRAGMA busy_timeout = 60000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        cur_mode = str(conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        if cur_mode != "wal":
            conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA temp_store = MEMORY;")
        conn.execute("PRAGMA cache_size = -65536;")

        # 1. Create schema & configure pipeline parameters
        t0 = time.perf_counter()
        conn.executescript(schema_sql)
        ensure_migrations_applied(conn)
        effective_ref_date = as_of_date or dt.date.today().isoformat()
        conn.execute(
            """
            INSERT INTO pipeline_config (config_id, as_of_date, lookback_days, dod_threshold_pct, base_currency)
            VALUES (1, ?, 120, ?, ?)
            ON CONFLICT(config_id) DO UPDATE SET
                as_of_date        = excluded.as_of_date,
                dod_threshold_pct = excluded.dod_threshold_pct,
                base_currency     = excluded.base_currency;
            """,
            (effective_ref_date, threshold, base_currency.upper()),
        )
        conn.commit()
        timings["1_schema_setup"] = time.perf_counter() - t0

        # 2. Load data (inbox scan, sample generator, or existing staging)
        t0 = time.perf_counter()
        if scan_inbox:
            scan_inbox_folder(conn, inbox_dir=Path(inbox_dir))
            conn.executescript(load_queries["reset_fact_and_quarantine"])
        elif not skip_load:
            end_dt = dt.date.fromisoformat(as_of_date) if as_of_date else None
            m_path = Path(manifest_path) if manifest_path else (Path(__file__).resolve().parent / "injected_issues.json")
            load_sample_data_to_db(
                conn,
                target_rows=rows,
                end_date=end_dt,
                inject_issues=not clean_data,
                manifest_path=m_path,
            )
        else:
            conn.executescript(load_queries["reset_fact_and_quarantine"])
        timings["2_load_staging"] = time.perf_counter() - t0

        # 3. Run pre-promotion DQ checks (DQ01..DQ09, DQ11) and log audit results
        t0 = time.perf_counter()
        params = {"run_id": run_id, "run_timestamp": run_timestamp}
        conn.execute(dq_queries["DQ_ROLLUP_PRE_PROMOTE"], params)
        conn.commit()
        timings["3_dq_pre_promote"] = time.perf_counter() - t0

        # 4. Promote clean rows -> fact_positions & route rejections -> quarantine_positions
        t0 = time.perf_counter()
        conn.executescript(load_queries["promote_clean_positions"])
        timings["4_promote_clean_rows"] = time.perf_counter() - t0

        # 5. Run post-promotion reconciliation bridge check (DQ10)
        t0 = time.perf_counter()
        conn.execute(dq_queries["DQ_ROLLUP_POST_PROMOTE"], params)
        conn.execute(dq_queries["SYNC_EXCEPTIONS_OPEN"], params)
        conn.execute(dq_queries["SYNC_EXCEPTIONS_HISTORY"], params)
        conn.execute(dq_queries["INIT_DRAFT_PUBLICATION"], params)
        conn.commit()
        timings["5_dq_post_promote"] = time.perf_counter() - t0

        # 6. Build reporting views
        t0 = time.perf_counter()
        conn.executescript(views_sql)
        conn.commit()
        timings["6_build_views"] = time.perf_counter() - t0

        # 7. Extract reports from SQL queries
        t0 = time.perf_counter()
        df_summary = query_to_dataframe(conn, report_queries["rpt_summary"], params)
        df_dq = query_to_dataframe(conn, report_queries["rpt_dq_results"], params)
        df_bridge = query_to_dataframe(conn, report_queries["rpt_reconciliation_bridge"])
        df_exp_prod = query_to_dataframe(conn, report_queries["rpt_exposure_by_product"])
        df_dod = query_to_dataframe(conn, report_queries["rpt_dod_change"])
        df_movers = query_to_dataframe(conn, report_queries["rpt_top_movers"])
        df_limits = query_to_dataframe(conn, report_queries["rpt_limit_utilization"])
        df_conc = query_to_dataframe(conn, report_queries["rpt_concentration"])
        df_top10_cp = query_to_dataframe(conn, report_queries["rpt_top_10_counterparties"])
        df_rolling = query_to_dataframe(conn, report_queries["rpt_rolling_exposure"])
        df_matrix = query_to_dataframe(conn, report_queries["rpt_assetclass_currency"])
        timings["7_query_reports"] = time.perf_counter() - t0

        # 8. Export CSV files and formatted Excel workbook
        t0 = time.perf_counter()
        out_dir = Path(export_dir)
        out_dir.mkdir(parents=True, exist_ok=True)

        csv_exports: list[tuple[str, pd.DataFrame]] = [
            ("summary.csv", df_summary),
            ("dq_results.csv", df_dq),
            ("reconciliation_bridge.csv", df_bridge),
            ("exposure_by_product_day.csv", df_exp_prod),
            ("dod_change.csv", df_dod),
            ("top_movers.csv", df_movers),
            ("limit_utilization.csv", df_limits),
            ("concentration.csv", df_conc),
            ("top_10_counterparties.csv", df_top10_cp),
            ("rolling_exposure.csv", df_rolling),
            ("exposure_by_assetclass_currency.csv", df_matrix),
        ]
        for fname, df in csv_exports:
            df.to_csv(out_dir / fname, index=False)

        excel_sheets: list[tuple[str, pd.DataFrame]] = [
            ("Summary", df_summary),
            ("DQ_Results", df_dq),
            ("Reconciliation_Bridge", df_bridge),
            ("Exposure_By_Product", df_exp_prod),
            ("DoD_Change", df_dod),
            ("Limit_Utilization", df_limits),
            ("Concentration", df_conc),
            ("Top_Movers", df_movers),
            ("Rolling_Exposure", df_rolling),
            ("AssetClass_Currency", df_matrix),
        ]
        xlsx_path = out_dir / "risk_report.xlsx"
        write_excel_workbook(excel_sheets, xlsx_path)
        timings["8_export_reports"] = time.perf_counter() - t0

        explain_outputs: dict[str, list[tuple]] = {}
        if show_benchmark:
            for key in ("explain_heavy_query_1", "explain_heavy_query_2"):
                explain_outputs[key] = conn.execute(report_queries[key]).fetchall()

    finally:
        conn.close()

    total_elapsed = time.perf_counter() - t_start

    summary_row = df_summary.iloc[0]
    print("=" * 78)
    print("RISK DATA VALIDATION AND REPORTING PIPELINE")
    print("=" * 78)
    print(f"Run ID               : {run_id}")
    print(f"Run Timestamp (UTC)  : {run_timestamp}")
    print(f"Database             : {db_path}")
    print(f"Publish Status       : {summary_row['publish_status']} (config v{int(summary_row['config_version'])})")
    print(f"Base Currency        : {summary_row['base_currency']}")
    print(f"Latest As-Of Date    : {summary_row['latest_as_of_date']}")
    print(f"Staging Rows         : {int(summary_row['staging_row_count']):,}")
    print(f"Promoted Fact Rows   : {int(summary_row['promoted_row_count']):,}")
    print(f"Quarantined Rows     : {int(summary_row['quarantined_row_count']):,}")
    print(f"Latest Base Exposure : {float(summary_row['latest_total_exposure']):,.2f} {summary_row['base_currency']}")
    print("-" * 78)
    print(
        f"DQ Summary           : PASS={int(summary_row['dq_pass_count'])} | "
        f"FAIL={int(summary_row['dq_fail_count'])} "
        f"(CRITICAL={int(summary_row['critical_fail_count'])}, "
        f"WARNING={int(summary_row['warning_fail_count'])}) | "
        f"OVERALL={summary_row['overall_dq_status']}"
    )
    print("-" * 78)
    print(f"{'Check':<6} {'Severity':<9} {'Status':<7} {'Failed Rows':>12}  {'Check Name'}")
    for r in df_dq.itertuples(index=False):
        print(
            f"{r.check_id:<6} {r.severity:<9} {r.status:<7} {int(r.failed_row_count):>12,}  {r.check_name}"
        )

    print("-" * 78)
    print("Biggest Movers (Latest Date Top 5):")
    if df_movers.empty:
        print("  (No DoD moves available)")
    else:
        for m in df_movers.itertuples(index=False):
            pct_str = f"{m.pct_change:+.2f}%" if pd.notna(m.pct_change) else "N/A"
            print(
                f"  #{int(m.mover_rank)} {m.product_id} ({m.product_name}): "
                f"Abs={m.abs_change:+,.2f} ({pct_str}) [{m.move_status}]"
            )

    print("-" * 78)
    print(f"Limit Breaches       : {int(summary_row['limit_breach_count'])} BREACH, "
          f"{int(summary_row['limit_warning_count'])} WARNING")
    print(f"Exports Written To   : {Path(export_dir).resolve()}")
    print(f"Total Runtime        : {total_elapsed:.2f}s")

    if show_benchmark:
        print("-" * 78)
        print("Stage Timings (seconds):")
        for k, v in timings.items():
            print(f"  {k:<24}: {v:.3f}s")
        for key, plan_rows in explain_outputs.items():
            print(f"\n{key}:")
            for pr in plan_rows:
                print(f"  {pr}")

    print("=" * 78)

    critical_failures = int(summary_row["critical_fail_count"])
    logger.info(
        "pipeline_completed",
        extra={
            "run_id": run_id,
            "duration_ms": round(total_elapsed * 1000, 2),
            "status_code": 1 if critical_failures > 0 else 0,
        },
    )
    return 1 if critical_failures > 0 else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the SQL-first Risk Data Validation and Reporting pipeline."
    )
    parser.add_argument("--db", default="risk_data.db", help="Path to SQLite database file.")
    parser.add_argument(
        "--as-of-date",
        default=None,
        help="Reference as-of date (YYYY-MM-DD). Defaults to today.",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=10.0,
        help="DoD percentage move threshold for alerts (default: 10.0).",
    )
    parser.add_argument(
        "--base-currency",
        default="USD",
        help="Reporting base currency ISO code (default: USD).",
    )
    parser.add_argument(
        "--export-dir",
        default="reports",
        help="Output directory for CSV reports and risk_report.xlsx.",
    )
    parser.add_argument(
        "--rows",
        type=int,
        default=100_000,
        help="Number of sample position rows to generate when loading.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Generate clean sample data without deliberate DQ errors.",
    )
    parser.add_argument(
        "--skip-load",
        action="store_true",
        help="Skip sample data generation and validate existing stg_positions.",
    )
    parser.add_argument(
        "--scan-inbox",
        action="store_true",
        help="Ingest files from inbox/ before running DQ validation and reporting.",
    )
    parser.add_argument(
        "--benchmark",
        action="store_true",
        help="Print stage-level timings and EXPLAIN QUERY PLAN diagnostics.",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    exit_code = run_pipeline(
        db_path=args.db,
        as_of_date=args.as_of_date,
        threshold=args.threshold,
        base_currency=args.base_currency,
        export_dir=args.export_dir,
        rows=args.rows,
        clean_data=args.clean,
        skip_load=args.skip_load,
        scan_inbox=args.scan_inbox,
        show_benchmark=args.benchmark,
    )
    sys.exit(exit_code)


if __name__ == "__main__":
    main()

"""FastAPI web backend for the Risk Data Validation and Reporting UI.

Serves the Carbon-Teal RiskOps Terminal dashboard backed directly by SQLite
views and named SQL queries in sql/*.sql. Includes bcrypt+JWT RBAC (Viewer,
Analyst, Admin), rate limiting, paginated DQ drill-downs, background job
locking/polling, /health diagnostics, and structured JSON logging.
"""

from __future__ import annotations

import collections
import datetime as dt
import os
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from auth import (
    COOKIE_NAME,
    ROLE_RANK,
    create_access_token,
    decode_access_token,
    seed_default_users,
    verify_password,
)
from ingest import (
    DEFAULT_INBOX_DIR,
    IngestionError,
    get_template_csv,
    ingest_bytes,
    scan_inbox_folder,
)
from logging_config import configure_json_logging
from migrations import ensure_migrations_applied
from run_pipeline import parse_named_sql, query_to_dataframe, run_pipeline, write_excel_workbook

BASE_DIR = Path(__file__).resolve().parent
SQL_DIR = BASE_DIR / "sql"
STATIC_DIR = BASE_DIR / "static"

DEFAULT_DB = os.environ.get("RISK_DB_PATH", str(BASE_DIR / "risk_data.db"))
DEFAULT_EXPORT_DIR = os.environ.get("RISK_EXPORT_DIR", str(BASE_DIR / "reports"))
MAX_DRILLDOWN_PAGE_SIZE = 200

ALLOWED_EXPORT_FILES = frozenset({
    "risk_report.xlsx",
    "summary.csv",
    "dq_results.csv",
    "reconciliation_bridge.csv",
    "exposure_by_product_day.csv",
    "dod_change.csv",
    "top_movers.csv",
    "limit_utilization.csv",
    "concentration.csv",
    "top_10_counterparties.csv",
    "rolling_exposure.csv",
    "exposure_by_assetclass_currency.csv",
})

DQ_DESCRIPTIONS: dict[str, str] = {
    "DQ01": "Records missing required identifiers or exposure values cannot be attributed to a product, counterparty, or book.",
    "DQ02": "Duplicate (position_id, as_of_date) keys: exact extras are quarantined; conflicting exposure keys are quarantined in full.",
    "DQ03": "Unsigned monetary risk measures (notional, market_value, exposure) cannot be negative in this reporting feed.",
    "DQ04": "Positions referencing unknown product_id or counterparty_id cannot join to reference limits or ratings.",
    "DQ05": "Missing weekday dates indicate an upstream EOD feed delivery gap.",
    "DQ06": "Dates outside the expected lookback window or in the future suggest stale or misdated source files.",
    "DQ07": "Statistical spikes (>3 sigma) or >50% day-over-day jumps may reflect pricing errors or fat-finger trades.",
    "DQ08": "Unrecognized ISO currency codes or lifecycle statuses violate downstream warehouse contracts.",
    "DQ09": "Daily row counts dropping >20% below the trailing 5-day average signal partial or truncated loads.",
    "DQ10": "Reconciliation bridge verifying Staging = Promoted + Quarantined with unexplained variance = 0.00.",
    "DQ11": "Non-base currency positions missing a daily fx_rates entry cannot convert into reporting base currency.",
}

logger = configure_json_logging(os.environ.get("LOG_LEVEL", "INFO"))


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class PipelineRunRequest(BaseModel):
    rows: int = Field(default=100_000, ge=100, le=1_000_000)
    threshold: float = Field(default=10.0, ge=0.0, le=100.0)
    clean_data: bool = False
    generate_demo: bool = False
    async_job: bool = False


class ThresholdUpdateRequest(BaseModel):
    threshold: float = Field(..., ge=0.0, le=100.0)


class ExceptionActionRequest(BaseModel):
    action: str = Field(..., pattern="^(acknowledge|resolve|waive)$")
    owner: str | None = None
    comment: str | None = None
    waiver_reason: str | None = None
    waiver_expiry: str | None = None
    changed_by: str | None = None


class PublishRequest(BaseModel):
    run_id: str
    approval_reason: str | None = None


class DqRuleUpdateRequest(BaseModel):
    enabled: bool
    severity: str = Field(..., pattern="^(CRITICAL|WARNING)$")
    threshold_value: float | None = None
    parameters_json: str | None = None


class ProductThresholdUpdateRequest(BaseModel):
    dod_threshold_pct: float = Field(..., ge=0.0, le=100.0)


class LimitUpsertRequest(BaseModel):
    entity_id: str
    limit_amount: float = Field(..., gt=0.0)
    effective_from: str = "1900-01-01"
    effective_to: str | None = None


def _env_demo_mode() -> bool:
    return os.environ.get("DEMO_MODE", "false").strip().lower() in ("1", "true", "yes")


class SlidingWindowRateLimiter:
    """Thread-safe per-client sliding window rate limiter."""

    def __init__(self, max_requests: int = 30, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, collections.deque[float]] = collections.defaultdict(collections.deque)
        self._lock = threading.Lock()

    def check(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            dq = self._hits[key]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                raise HTTPException(
                    status_code=429,
                    detail="Rate limit exceeded. Please wait before retrying.",
                    headers={"Retry-After": str(self.window_seconds)},
                )
            dq.append(now)


def create_app(
    db_path: str | Path = DEFAULT_DB,
    export_dir: str | Path = DEFAULT_EXPORT_DIR,
    demo_mode: bool | None = None,
    inbox_dir: str | Path = DEFAULT_INBOX_DIR,
    rate_limit_max: int | None = None,
    rate_limit_window: int | None = None,
) -> FastAPI:
    """Create and configure the FastAPI dashboard application."""
    app = FastAPI(title="Risk Data Validation & Reporting", version="2.0.0")
    app.state.db_path = str(db_path)
    app.state.export_dir = str(export_dir)
    app.state.demo_mode = demo_mode
    app.state.inbox_dir = str(inbox_dir)

    rl_max = rate_limit_max if rate_limit_max is not None else int(os.environ.get("RATE_LIMIT_MAX_REQUESTS", "30"))
    rl_win = rate_limit_window if rate_limit_window is not None else int(os.environ.get("RATE_LIMIT_WINDOW_SECONDS", "60"))
    rate_limiter = SlidingWindowRateLimiter(max_requests=rl_max, window_seconds=rl_win)
    pipeline_lock = threading.Lock()
    db_init_lock = threading.Lock()
    db_bootstrapped_paths: set[str] = set()

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    def is_demo_enabled() -> bool:
        if app.state.demo_mode is not None:
            return bool(app.state.demo_mode)
        return _env_demo_mode()

    def get_conn() -> sqlite3.Connection:
        db_file = Path(app.state.db_path)
        resolved = str(db_file.resolve())
        if not db_file.exists() or resolved not in db_bootstrapped_paths:
            with db_init_lock:
                if not db_file.exists():
                    db_bootstrapped_paths.discard(resolved)
                    if is_demo_enabled():
                        run_pipeline(
                            db_path=str(db_file),
                            export_dir=app.state.export_dir,
                            rows=100_000,
                            clean_data=False,
                        )
                    else:
                        conn_init = sqlite3.connect(str(db_file), timeout=60.0)
                        try:
                            conn_init.execute("PRAGMA busy_timeout = 60000;")
                            conn_init.execute("PRAGMA journal_mode = WAL;")
                            conn_init.execute("PRAGMA foreign_keys = ON;")
                            conn_init.executescript((SQL_DIR / "01_schema.sql").read_text(encoding="utf-8"))
                            ensure_migrations_applied(conn_init)
                            conn_init.executescript((SQL_DIR / "05_views.sql").read_text(encoding="utf-8"))
                            conn_init.commit()
                        finally:
                            conn_init.close()
                if resolved not in db_bootstrapped_paths:
                    conn_boot = sqlite3.connect(str(db_file), timeout=60.0, check_same_thread=False)
                    try:
                        conn_boot.execute("PRAGMA busy_timeout = 60000;")
                        mode = str(conn_boot.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
                        if mode != "wal":
                            conn_boot.execute("PRAGMA journal_mode = WAL;")
                        conn_boot.execute("PRAGMA foreign_keys = ON;")
                        has_users = conn_boot.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users';"
                        ).fetchone()
                        if not has_users:
                            conn_boot.executescript((SQL_DIR / "01_schema.sql").read_text(encoding="utf-8"))
                        ensure_migrations_applied(conn_boot)
                        seed_default_users(conn_boot)
                        conn_boot.commit()
                        db_bootstrapped_paths.add(resolved)
                    finally:
                        conn_boot.close()

        conn = sqlite3.connect(str(db_file), timeout=60.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 60000;")
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        return [dict(r) for r in rows]

    def _bump_config_version(conn: sqlite3.Connection) -> int:
        conn.execute("UPDATE pipeline_config SET config_version = config_version + 1 WHERE config_id = 1;")
        row = conn.execute("SELECT config_version FROM pipeline_config WHERE config_id = 1;").fetchone()
        return int(row["config_version"]) if row else 1

    def _extract_token(request: Request) -> str | None:
        auth_hdr = request.headers.get("Authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            return auth_hdr[7:].strip()
        return request.cookies.get(COOKIE_NAME)

    def get_current_user(request: Request) -> dict[str, Any]:
        token = _extract_token(request)
        if not token:
            raise HTTPException(status_code=401, detail="Authentication required.")
        try:
            claims = decode_access_token(token)
        except Exception as exc:
            raise HTTPException(status_code=401, detail="Invalid or expired session token.") from exc

        username = claims.get("sub")
        conn = get_conn()
        try:
            user = conn.execute(
                "SELECT username, role, active FROM users WHERE username = ?;",
                (username,),
            ).fetchone()
            if not user or not user["active"]:
                raise HTTPException(status_code=401, detail="User account inactive or missing.")
            return {"username": user["username"], "role": user["role"]}
        finally:
            conn.close()

    def require_role(min_role: str):
        def _checker(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
            if ROLE_RANK.get(user["role"], 0) < ROLE_RANK[min_role]:
                raise HTTPException(
                    status_code=403,
                    detail=f"Insufficient permissions: '{min_role}' role required (current: '{user['role']}').",
                )
            return user

        return _checker

    def enforce_rate_limit(request: Request) -> None:
        client_ip = request.client.host if request.client else "unknown"
        rate_limiter.check(f"{client_ip}:{request.url.path}")

    def _refresh_published_exports(conn: sqlite3.Connection, run_id: str, run_ts: str) -> None:
        report_queries = parse_named_sql(SQL_DIR / "04_reports.sql")
        params = {"run_id": run_id, "run_timestamp": run_ts}
        out_dir = Path(app.state.export_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        df_summary = query_to_dataframe(conn, report_queries["rpt_summary"], params)
        df_dq = query_to_dataframe(conn, report_queries["rpt_dq_results"], params)
        df_bridge = query_to_dataframe(conn, report_queries["rpt_reconciliation_bridge"])
        df_exp_prod = query_to_dataframe(conn, report_queries["rpt_exposure_by_product"])
        df_dod = query_to_dataframe(conn, report_queries["rpt_dod_change"])
        df_movers = query_to_dataframe(conn, report_queries["rpt_top_movers"])
        df_limits = query_to_dataframe(conn, report_queries["rpt_limit_utilization"])
        df_conc = query_to_dataframe(conn, report_queries["rpt_concentration"])
        df_rolling = query_to_dataframe(conn, report_queries["rpt_rolling_exposure"])
        df_matrix = query_to_dataframe(conn, report_queries["rpt_assetclass_currency"])
        df_summary.to_csv(out_dir / "summary.csv", index=False)
        excel_sheets = [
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
        write_excel_workbook(excel_sheets, out_dir / "risk_report.xlsx")

    @app.middleware("http")
    async def structured_request_log(request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        logger.info(
            "http_request",
            extra={
                "endpoint": f"{request.method} {request.url.path}",
                "status_code": response.status_code,
                "duration_ms": duration_ms,
            },
        )
        return response

    @app.get("/health")
    def healthcheck() -> JSONResponse:
        conn = get_conn()
        try:
            conn.execute("SELECT 1;").fetchone()
            mig_row = conn.execute(
                "SELECT version FROM schema_migrations ORDER BY applied_at DESC, version DESC LIMIT 1;"
            ).fetchone()
            return JSONResponse(
                {
                    "status": "ok",
                    "database": "sqlite",
                    "schema_version": mig_row["version"] if mig_row else "unknown",
                    "pipeline_busy": pipeline_lock.locked(),
                    "demo_mode": is_demo_enabled(),
                    "timestamp": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
        finally:
            conn.close()

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="Frontend index.html not found.")
        return HTMLResponse(index_path.read_text(encoding="utf-8"))

    @app.post("/api/auth/login")
    def login(payload: LoginRequest, response: Response) -> dict[str, Any]:
        conn = get_conn()
        try:
            user = conn.execute(
                "SELECT username, password_hash, role, active FROM users WHERE username = ?;",
                (payload.username.strip(),),
            ).fetchone()
            if not user or not user["active"] or not verify_password(payload.password, user["password_hash"]):
                raise HTTPException(status_code=401, detail="Invalid username or password.")

            token = create_access_token(user["username"], user["role"])
            response.set_cookie(
                key=COOKIE_NAME,
                value=token,
                httponly=True,
                samesite="lax",
                max_age=12 * 3600,
            )
            logger.info("user_login", extra={"user": user["username"], "role": user["role"]})
            return {
                "access_token": token,
                "token_type": "bearer",
                "username": user["username"],
                "role": user["role"],
            }
        finally:
            conn.close()

    @app.post("/api/auth/logout")
    def logout(response: Response) -> dict[str, str]:
        response.delete_cookie(COOKIE_NAME)
        return {"status": "logged_out"}

    @app.get("/api/auth/me")
    def auth_me(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        return user

    @app.get("/api/templates/{dataset_type}.csv", response_class=PlainTextResponse)
    def download_template(
        dataset_type: str,
        user: dict[str, Any] = Depends(require_role("Viewer")),
    ) -> PlainTextResponse:
        try:
            csv_body = get_template_csv(dataset_type)
        except IngestionError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return PlainTextResponse(
            content=csv_body,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{dataset_type}_template.csv"'},
        )

    @app.get("/api/metadata")
    def get_metadata(user: dict[str, Any] = Depends(require_role("Viewer"))) -> dict[str, Any]:
        conn = get_conn()
        try:
            dates = [
                r["as_of_date"]
                for r in conn.execute(
                    "SELECT DISTINCT as_of_date FROM fact_positions ORDER BY as_of_date DESC;"
                ).fetchall()
            ]
            asset_classes = [
                r["asset_class"]
                for r in conn.execute(
                    "SELECT DISTINCT asset_class FROM dim_product ORDER BY asset_class;"
                ).fetchall()
            ]
            products = _rows_to_dicts(
                conn.execute(
                    "SELECT product_id, product_name, asset_class, currency FROM dim_product ORDER BY product_id;"
                ).fetchall()
            )
            counterparties = _rows_to_dicts(
                conn.execute(
                    "SELECT counterparty_id, counterparty_name, rating, country FROM dim_counterparty ORDER BY counterparty_id;"
                ).fetchall()
            )
            cfg = conn.execute(
                "SELECT as_of_date, lookback_days, dod_threshold_pct, base_currency, config_version FROM pipeline_config WHERE config_id = 1;"
            ).fetchone()
            runs = _rows_to_dicts(
                conn.execute(
                    """
                    SELECT
                        run_id,
                        run_timestamp,
                        MAX(config_version) AS config_version,
                        SUM(CASE WHEN status = 'PASS' THEN 1 ELSE 0 END) AS pass_count,
                        SUM(CASE WHEN status = 'FAIL' THEN 1 ELSE 0 END) AS fail_count,
                        SUM(CASE WHEN status = 'FAIL' AND severity = 'CRITICAL' THEN 1 ELSE 0 END) AS critical_fails
                    FROM dq_check_results
                    GROUP BY run_id, run_timestamp
                    ORDER BY run_timestamp DESC
                    LIMIT 15;
                    """
                ).fetchall()
            )
            loads = _rows_to_dicts(
                conn.execute(
                    """
                    SELECT load_id, file_name, dataset_type, sha256, row_count, as_of_date_scope, loaded_by, loaded_at
                    FROM load_runs
                    ORDER BY loaded_at DESC
                    LIMIT 20;
                    """
                ).fetchall()
            )
            demo_loaded = any(lr["dataset_type"] == "demo" for lr in loads)
            return {
                "user": user,
                "dates": dates,
                "latest_date": dates[0] if dates else None,
                "asset_classes": asset_classes,
                "products": products,
                "counterparties": counterparties,
                "config": dict(cfg)
                if cfg
                else {
                    "as_of_date": None,
                    "lookback_days": 120,
                    "dod_threshold_pct": 10.0,
                    "base_currency": "USD",
                    "config_version": 1,
                },
                "runs": runs,
                "load_runs": loads,
                "demo_mode": is_demo_enabled(),
                "is_synthetic_demo": demo_loaded,
            }
        finally:
            conn.close()

    @app.get("/api/dashboard")
    def get_dashboard(
        as_of_date: str | None = Query(default=None),
        asset_class: str | None = Query(default=None),
        threshold: float | None = Query(default=None, ge=0.0, le=100.0),
        run_id: str | None = Query(default=None),
        user: dict[str, Any] = Depends(require_role("Viewer")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            # Viewers can preview with query params without persisting config edits
            if threshold is not None and ROLE_RANK.get(user["role"], 0) >= ROLE_RANK["Analyst"]:
                conn.execute(
                    "UPDATE pipeline_config SET dod_threshold_pct = ? WHERE config_id = 1;",
                    (threshold,),
                )
                conn.commit()

            cfg_row = conn.execute(
                "SELECT as_of_date, lookback_days, dod_threshold_pct, base_currency, config_version FROM pipeline_config WHERE config_id = 1;"
            ).fetchone()
            active_threshold = float(threshold) if threshold is not None else (float(cfg_row["dod_threshold_pct"]) if cfg_row else 10.0)
            base_currency = str(cfg_row["base_currency"]) if cfg_row else "USD"
            config_version = int(cfg_row["config_version"]) if cfg_row else 1

            target_date = as_of_date
            if not target_date:
                row = conn.execute("SELECT MAX(as_of_date) AS max_date FROM fact_positions;").fetchone()
                target_date = row["max_date"] if row else None

            if not run_id:
                run_row = conn.execute(
                    "SELECT run_id, run_timestamp FROM dq_check_results ORDER BY run_timestamp DESC LIMIT 1;"
                ).fetchone()
                active_run_id = run_row["run_id"] if run_row else None
                active_run_ts = run_row["run_timestamp"] if run_row else None
            else:
                run_row = conn.execute(
                    "SELECT run_id, run_timestamp FROM dq_check_results WHERE run_id = ? LIMIT 1;",
                    (run_id,),
                ).fetchone()
                active_run_id = run_row["run_id"] if run_row else run_id
                active_run_ts = run_row["run_timestamp"] if run_row else None

            pub_row = (
                conn.execute(
                    """
                    SELECT publication_id, publish_status, critical_fail_count, waived_critical_count,
                           approved_by, approval_reason, config_version, published_at
                    FROM report_publications
                    WHERE run_id = ?
                    LIMIT 1;
                    """,
                    (active_run_id,),
                ).fetchone()
                if active_run_id
                else None
            )

            ac_filter = asset_class if asset_class and asset_class != "ALL" else None
            stg_count = conn.execute("SELECT COUNT(*) FROM stg_positions;").fetchone()[0]
            fact_count = conn.execute("SELECT COUNT(*) FROM fact_positions;").fetchone()[0]
            quar_count = conn.execute("SELECT COUNT(*) FROM quarantine_positions;").fetchone()[0]

            date_filter_sql = "WHERE f.as_of_date = :target_date"
            ac_sql = "AND p.asset_class = :asset_class" if ac_filter else ""
            params: dict[str, Any] = {"target_date": target_date}
            if ac_filter:
                params["asset_class"] = ac_filter

            kpis_row = conn.execute(
                f"""
                SELECT
                    COUNT(*)                                     AS position_count,
                    ROUND(COALESCE(SUM(f.exposure_base), 0.0), 2) AS total_exposure,
                    ROUND(COALESCE(SUM(f.notional), 0.0), 2)     AS total_notional,
                    ROUND(COALESCE(SUM(f.market_value), 0.0), 2) AS total_market_value
                FROM fact_positions AS f
                INNER JOIN dim_product AS p ON p.product_id = f.product_id
                {date_filter_sql}
                {ac_sql};
                """,
                params,
            ).fetchone()

            prior_date_row = (
                conn.execute(
                    "SELECT MAX(as_of_date) AS prev_date FROM fact_positions WHERE as_of_date < ?;",
                    (target_date,),
                ).fetchone()
                if target_date
                else None
            )
            prior_date = prior_date_row["prev_date"] if prior_date_row else None

            prior_exposure = 0.0
            if prior_date:
                prev_params: dict[str, Any] = {"target_date": prior_date}
                if ac_filter:
                    prev_params["asset_class"] = ac_filter
                prior_row = conn.execute(
                    f"""
                    SELECT ROUND(COALESCE(SUM(f.exposure_base), 0.0), 2) AS total_exposure
                    FROM fact_positions AS f
                    INNER JOIN dim_product AS p ON p.product_id = f.product_id
                    WHERE f.as_of_date = :target_date
                    {ac_sql};
                    """,
                    prev_params,
                ).fetchone()
                prior_exposure = float(prior_row["total_exposure"]) if prior_row else 0.0

            curr_exposure = float(kpis_row["total_exposure"]) if kpis_row else 0.0
            portfolio_dod_abs = round(curr_exposure - prior_exposure, 2) if prior_date else None
            portfolio_dod_pct = (
                round((curr_exposure - prior_exposure) * 100.0 / prior_exposure, 2)
                if prior_date and prior_exposure > 0.0
                else None
            )

            active_exc_rows = _rows_to_dicts(
                conn.execute(
                    """
                    SELECT exception_id, run_id, check_id, as_of_date, status, owner,
                           comment, waiver_reason, waiver_expiry, created_at, updated_at
                    FROM exceptions
                    ORDER BY updated_at DESC;
                    """
                ).fetchall()
            )
            exc_by_check: dict[str, dict[str, Any]] = {}
            for er in active_exc_rows:
                if er["check_id"] not in exc_by_check:
                    exc_by_check[er["check_id"]] = er

            dq_rows = []
            if active_run_id:
                raw_dq = conn.execute(
                    """
                    SELECT run_id, run_timestamp, check_id, check_name, severity, status, failed_row_count, details, config_version
                    FROM dq_check_results
                    WHERE run_id = ?
                    ORDER BY check_id;
                    """,
                    (active_run_id,),
                ).fetchall()
                for r in raw_dq:
                    item = dict(r)
                    item["business_impact"] = DQ_DESCRIPTIONS.get(r["check_id"], "")
                    item["exception"] = exc_by_check.get(r["check_id"])
                    dq_rows.append(item)

            dq_pass = sum(1 for r in dq_rows if r["status"] == "PASS")
            dq_fail = sum(1 for r in dq_rows if r["status"] == "FAIL")
            crit_fail = sum(1 for r in dq_rows if r["status"] == "FAIL" and r["severity"] == "CRITICAL")
            warn_fail = sum(1 for r in dq_rows if r["status"] == "FAIL" and r["severity"] == "WARNING")
            overall_dq_status = "FAIL" if crit_fail > 0 else "PASS"

            limit_rows = _rows_to_dicts(
                conn.execute(
                    """
                    WITH sel_exp AS (
                        SELECT f.product_id, SUM(f.exposure_base) AS current_exposure
                        FROM fact_positions AS f
                        WHERE f.as_of_date = :target_date
                        GROUP BY f.product_id
                    ),
                    active_lim AS (
                        SELECT
                            rl.product_id,
                            rl.limit_amount,
                            rl.effective_from,
                            rl.effective_to,
                            ROW_NUMBER() OVER (
                                PARTITION BY rl.product_id
                                ORDER BY rl.effective_from DESC, rl.limit_id DESC
                            ) AS lim_rn
                        FROM risk_limits AS rl
                        WHERE :target_date IS NOT NULL
                          AND rl.effective_from <= :target_date
                          AND (rl.effective_to IS NULL OR rl.effective_to >= :target_date)
                    ),
                    calc AS (
                        SELECT
                            :target_date AS as_of_date,
                            p.product_id,
                            p.product_name,
                            p.asset_class,
                            p.currency,
                            al.effective_from,
                            al.effective_to,
                            ROUND(COALESCE(se.current_exposure, 0.0), 2) AS current_exposure,
                            ROUND(al.limit_amount, 2) AS limit_amount,
                            CASE
                                WHEN al.limit_amount > 0.0
                                THEN COALESCE(se.current_exposure, 0.0) * 100.0 / al.limit_amount
                                ELSE 0.0
                            END AS raw_util_pct
                        FROM active_lim AS al
                        INNER JOIN dim_product AS p ON p.product_id = al.product_id
                        LEFT JOIN sel_exp AS se ON se.product_id = al.product_id
                        WHERE al.lim_rn = 1
                          AND (:asset_class IS NULL OR p.asset_class = :asset_class)
                    )
                    SELECT
                        as_of_date,
                        product_id,
                        product_name,
                        asset_class,
                        currency,
                        effective_from,
                        effective_to,
                        current_exposure,
                        limit_amount,
                        ROUND(limit_amount - current_exposure, 2) AS headroom_amount,
                        ROUND(raw_util_pct, 2) AS utilization_pct,
                        CASE
                            WHEN raw_util_pct > 100.0 THEN 'BREACH'
                            WHEN raw_util_pct > 80.0 THEN 'WARNING'
                            ELSE 'OK'
                        END AS limit_status
                    FROM calc
                    ORDER BY raw_util_pct DESC, product_id ASC;
                    """,
                    {"target_date": target_date, "asset_class": ac_filter},
                ).fetchall()
            )
            limit_breaches = sum(1 for r in limit_rows if r["limit_status"] == "BREACH")
            limit_warnings = sum(1 for r in limit_rows if r["limit_status"] == "WARNING")

            cpty_limit_rows = _rows_to_dicts(
                conn.execute(
                    """
                    WITH sel_exp AS (
                        SELECT f.counterparty_id, SUM(f.exposure_base) AS current_exposure
                        FROM fact_positions AS f
                        WHERE f.as_of_date = :target_date
                        GROUP BY f.counterparty_id
                    ),
                    active_lim AS (
                        SELECT
                            cl.counterparty_id,
                            cl.limit_amount,
                            cl.effective_from,
                            cl.effective_to,
                            ROW_NUMBER() OVER (
                                PARTITION BY cl.counterparty_id
                                ORDER BY cl.effective_from DESC, cl.limit_id DESC
                            ) AS lim_rn
                        FROM counterparty_limits AS cl
                        WHERE :target_date IS NOT NULL
                          AND cl.effective_from <= :target_date
                          AND (cl.effective_to IS NULL OR cl.effective_to >= :target_date)
                    ),
                    calc AS (
                        SELECT
                            :target_date AS as_of_date,
                            c.counterparty_id,
                            c.counterparty_name,
                            c.rating,
                            c.country,
                            al.effective_from,
                            al.effective_to,
                            ROUND(COALESCE(se.current_exposure, 0.0), 2) AS current_exposure,
                            ROUND(al.limit_amount, 2) AS limit_amount,
                            CASE
                                WHEN al.limit_amount > 0.0
                                THEN COALESCE(se.current_exposure, 0.0) * 100.0 / al.limit_amount
                                ELSE 0.0
                            END AS raw_util_pct
                        FROM active_lim AS al
                        INNER JOIN dim_counterparty AS c ON c.counterparty_id = al.counterparty_id
                        LEFT JOIN sel_exp AS se ON se.counterparty_id = al.counterparty_id
                        WHERE al.lim_rn = 1
                    )
                    SELECT
                        as_of_date,
                        counterparty_id,
                        counterparty_name,
                        rating,
                        country,
                        effective_from,
                        effective_to,
                        current_exposure,
                        limit_amount,
                        ROUND(limit_amount - current_exposure, 2) AS headroom_amount,
                        ROUND(raw_util_pct, 2) AS utilization_pct,
                        CASE
                            WHEN raw_util_pct > 100.0 THEN 'BREACH'
                            WHEN raw_util_pct > 80.0 THEN 'WARNING'
                            ELSE 'OK'
                        END AS limit_status
                    FROM calc
                    ORDER BY raw_util_pct DESC, counterparty_id ASC;
                    """,
                    {"target_date": target_date},
                ).fetchall()
            )

            dod_rows = _rows_to_dicts(
                conn.execute(
                    """
                    SELECT
                        d.as_of_date,
                        d.product_id,
                        d.product_name,
                        d.asset_class,
                        d.product_currency,
                        d.base_currency,
                        d.current_exposure,
                        d.prior_exposure,
                        d.abs_change,
                        d.pct_change,
                        COALESCE(pdt.dod_threshold_pct, :active_threshold) AS threshold_pct,
                        CASE
                            WHEN d.pct_change IS NOT NULL
                             AND ABS(d.pct_change) > COALESCE(pdt.dod_threshold_pct, :active_threshold)
                            THEN 'ALERT'
                            ELSE 'OK'
                        END AS move_status,
                        r.rolling_5d_avg,
                        r.rolling_5d_max
                    FROM v_dod_change AS d
                    LEFT JOIN product_dod_thresholds AS pdt
                        ON pdt.product_id = d.product_id
                    LEFT JOIN v_rolling_exposure AS r
                        ON r.as_of_date = d.as_of_date AND r.product_id = d.product_id
                    WHERE d.as_of_date = :target_date
                      AND (:asset_class IS NULL OR d.asset_class = :asset_class)
                    ORDER BY ABS(COALESCE(d.abs_change, 0.0)) DESC, d.product_id ASC;
                    """,
                    {"target_date": target_date, "asset_class": ac_filter, "active_threshold": active_threshold},
                ).fetchall()
            )

            top_movers = [
                {**r, "mover_rank": idx}
                for idx, r in enumerate(
                    [row for row in dod_rows if row["abs_change"] is not None][:5],
                    start=1,
                )
            ]

            conc_rows = _rows_to_dicts(
                conn.execute(
                    """
                    WITH prod_agg AS (
                        SELECT
                            'PRODUCT' AS dimension_type,
                            p.product_id AS entity_id,
                            p.product_name AS entity_name,
                            p.asset_class AS entity_category,
                            SUM(f.exposure_base) AS total_exposure
                        FROM fact_positions AS f
                        INNER JOIN dim_product AS p ON p.product_id = f.product_id
                        WHERE f.as_of_date = :target_date
                          AND (:asset_class IS NULL OR p.asset_class = :asset_class)
                        GROUP BY p.product_id, p.product_name, p.asset_class
                    ),
                    cpty_agg AS (
                        SELECT
                            'COUNTERPARTY' AS dimension_type,
                            c.counterparty_id AS entity_id,
                            c.counterparty_name AS entity_name,
                            c.rating || ' / ' || c.country AS entity_category,
                            SUM(f.exposure_base) AS total_exposure
                        FROM fact_positions AS f
                        INNER JOIN dim_product AS p ON p.product_id = f.product_id
                        INNER JOIN dim_counterparty AS c ON c.counterparty_id = f.counterparty_id
                        WHERE f.as_of_date = :target_date
                          AND (:asset_class IS NULL OR p.asset_class = :asset_class)
                        GROUP BY c.counterparty_id, c.counterparty_name, c.rating, c.country
                    ),
                    combined AS (
                        SELECT * FROM prod_agg
                        UNION ALL
                        SELECT * FROM cpty_agg
                    ),
                    ranked AS (
                        SELECT
                            dimension_type,
                            entity_id,
                            entity_name,
                            entity_category,
                            ROUND(total_exposure, 2) AS total_exposure,
                            ROUND(SUM(total_exposure) OVER (PARTITION BY dimension_type), 2) AS portfolio_total_exposure,
                            CASE
                                WHEN SUM(total_exposure) OVER (PARTITION BY dimension_type) > 0.0
                                THEN ROUND(total_exposure * 100.0 / SUM(total_exposure) OVER (PARTITION BY dimension_type), 2)
                                ELSE 0.0
                            END AS share_of_total_pct,
                            RANK() OVER (PARTITION BY dimension_type ORDER BY total_exposure DESC, entity_id ASC) AS concentration_rank
                        FROM combined
                    )
                    SELECT
                        dimension_type,
                        concentration_rank,
                        entity_id,
                        entity_name,
                        entity_category,
                        total_exposure,
                        portfolio_total_exposure,
                        share_of_total_pct,
                        CASE WHEN dimension_type = 'COUNTERPARTY' AND concentration_rank <= 10 THEN 'YES' ELSE 'NO' END AS is_top_10_counterparty
                    FROM ranked
                    ORDER BY dimension_type ASC, concentration_rank ASC;
                    """,
                    {"target_date": target_date, "asset_class": ac_filter},
                ).fetchall()
            )
            cpty_conc = [r for r in conc_rows if r["dimension_type"] == "COUNTERPARTY"]
            prod_conc = [r for r in conc_rows if r["dimension_type"] == "PRODUCT"]
            top_cpty_share = cpty_conc[0]["share_of_total_pct"] if cpty_conc else 0.0
            top_cpty_name = cpty_conc[0]["entity_name"] if cpty_conc else "N/A"

            matrix_rows = _rows_to_dicts(
                conn.execute(
                    """
                    WITH grouped AS (
                        SELECT
                            p.asset_class,
                            COUNT(*) AS position_count,
                            ROUND(SUM(CASE WHEN f.currency = 'USD' THEN f.exposure_base ELSE 0.0 END), 2) AS usd_exposure,
                            ROUND(SUM(CASE WHEN f.currency = 'EUR' THEN f.exposure_base ELSE 0.0 END), 2) AS eur_exposure,
                            ROUND(SUM(CASE WHEN f.currency = 'GBP' THEN f.exposure_base ELSE 0.0 END), 2) AS gbp_exposure,
                            ROUND(SUM(CASE WHEN f.currency = 'JPY' THEN f.exposure_base ELSE 0.0 END), 2) AS jpy_exposure,
                            ROUND(SUM(CASE WHEN f.currency = 'CHF' THEN f.exposure_base ELSE 0.0 END), 2) AS chf_exposure,
                            ROUND(SUM(CASE WHEN f.currency NOT IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF') THEN f.exposure_base ELSE 0.0 END), 2) AS other_ccy_exposure,
                            ROUND(SUM(f.exposure_base), 2) AS total_exposure
                        FROM fact_positions AS f
                        INNER JOIN dim_product AS p ON p.product_id = f.product_id
                        WHERE f.as_of_date = :target_date
                          AND (:asset_class IS NULL OR p.asset_class = :asset_class)
                        GROUP BY p.asset_class
                    )
                    SELECT
                        asset_class,
                        position_count,
                        usd_exposure,
                        eur_exposure,
                        gbp_exposure,
                        jpy_exposure,
                        chf_exposure,
                        other_ccy_exposure,
                        total_exposure,
                        CASE
                            WHEN SUM(total_exposure) OVER () > 0.0
                            THEN ROUND(total_exposure * 100.0 / SUM(total_exposure) OVER (), 2)
                            ELSE 0.0
                        END AS share_of_total_pct
                    FROM grouped
                    ORDER BY total_exposure DESC;
                    """,
                    {"target_date": target_date, "asset_class": ac_filter},
                ).fetchall()
            )

            trend_rows = _rows_to_dicts(
                conn.execute(
                    """
                    WITH daily AS (
                        SELECT
                            as_of_date,
                            ROUND(SUM(total_exposure), 2) AS total_exposure,
                            SUM(position_count) AS position_count
                        FROM v_exposure_by_product_day
                        WHERE (:asset_class IS NULL OR asset_class = :asset_class)
                        GROUP BY as_of_date
                    )
                    SELECT
                        as_of_date,
                        total_exposure,
                        position_count,
                        ROUND(AVG(total_exposure) OVER (ORDER BY as_of_date ROWS BETWEEN 4 PRECEDING AND CURRENT ROW), 2) AS rolling_5d_avg,
                        ROUND(MAX(total_exposure) OVER (ORDER BY as_of_date ROWS BETWEEN 4 PRECEDING AND CURRENT ROW), 2) AS rolling_5d_max
                    FROM daily
                    ORDER BY as_of_date ASC;
                    """,
                    {"asset_class": ac_filter},
                ).fetchall()
            )

            spark_rows = (
                conn.execute(
                    """
                    WITH recent_dates AS (
                        SELECT DISTINCT as_of_date
                        FROM v_exposure_by_product_day
                        WHERE as_of_date <= :target_date
                        ORDER BY as_of_date DESC
                        LIMIT 15
                    )
                    SELECT
                        v.product_id,
                        v.as_of_date,
                        v.total_exposure
                    FROM v_exposure_by_product_day AS v
                    INNER JOIN recent_dates AS rd ON rd.as_of_date = v.as_of_date
                    WHERE (:asset_class IS NULL OR v.asset_class = :asset_class)
                    ORDER BY v.product_id ASC, v.as_of_date ASC;
                    """,
                    {"target_date": target_date, "asset_class": ac_filter},
                ).fetchall()
                if target_date
                else []
            )
            sparklines: dict[str, list[float]] = {}
            for sr in spark_rows:
                sparklines.setdefault(sr["product_id"], []).append(float(sr["total_exposure"]))

            bridge_rows = _rows_to_dicts(
                conn.execute(
                    "SELECT bridge_step, reason_code, row_count, native_exposure, base_exposure FROM v_reconciliation_bridge ORDER BY sort_order ASC, row_count DESC;"
                ).fetchall()
            )
            load_runs = _rows_to_dicts(
                conn.execute(
                    "SELECT load_id, file_name, dataset_type, sha256, row_count, as_of_date_scope, loaded_by, loaded_at FROM load_runs ORDER BY loaded_at DESC LIMIT 15;"
                ).fetchall()
            )
            dq_history = _rows_to_dicts(
                conn.execute(
                    "SELECT run_id, run_date, run_timestamp, config_version, pass_count, fail_count, critical_fails, pass_rate_pct FROM v_dq_pass_rate_history;"
                ).fetchall()
            )
            dq_check_trends = _rows_to_dicts(
                conn.execute(
                    "SELECT check_id, check_name, run_count, fail_runs, avg_failed_rows, max_failed_rows, check_pass_rate_pct FROM v_dq_check_trends;"
                ).fetchall()
            )

            demo_loaded = any(lr["dataset_type"] == "demo" for lr in load_runs)

            return {
                "user": user,
                "filters": {
                    "as_of_date": target_date,
                    "prior_date": prior_date,
                    "asset_class": ac_filter or "ALL",
                    "threshold": active_threshold,
                    "base_currency": base_currency,
                    "config_version": config_version,
                    "run_id": active_run_id,
                    "run_timestamp": active_run_ts,
                },
                "publication": dict(pub_row)
                if pub_row
                else {
                    "publish_status": "DRAFT",
                    "critical_fail_count": crit_fail,
                    "waived_critical_count": 0,
                    "approved_by": None,
                    "approval_reason": None,
                },
                "demo_mode": is_demo_enabled(),
                "is_synthetic_demo": demo_loaded,
                "kpis": {
                    "staging_row_count": stg_count,
                    "promoted_row_count": fact_count,
                    "quarantined_row_count": quar_count,
                    "clean_rate_pct": round(fact_count * 100.0 / stg_count, 2) if stg_count > 0 else 100.0,
                    "selected_position_count": int(kpis_row["position_count"]) if kpis_row else 0,
                    "total_exposure": curr_exposure,
                    "total_notional": float(kpis_row["total_notional"]) if kpis_row else 0.0,
                    "total_market_value": float(kpis_row["total_market_value"]) if kpis_row else 0.0,
                    "portfolio_dod_abs": portfolio_dod_abs,
                    "portfolio_dod_pct": portfolio_dod_pct,
                    "dq_pass_count": dq_pass,
                    "dq_fail_count": dq_fail,
                    "critical_fail_count": crit_fail,
                    "warning_fail_count": warn_fail,
                    "overall_dq_status": overall_dq_status,
                    "limit_breach_count": limit_breaches,
                    "limit_warning_count": limit_warnings,
                    "limit_ok_count": max(0, len(limit_rows) - limit_breaches - limit_warnings),
                    "top_cpty_share_pct": top_cpty_share,
                    "top_cpty_name": top_cpty_name,
                },
                "dq_results": dq_rows,
                "exceptions": active_exc_rows,
                "dq_history": dq_history,
                "dq_check_trends": dq_check_trends,
                "reconciliation_bridge": bridge_rows,
                "load_runs": load_runs,
                "top_movers": top_movers,
                "dod_change": dod_rows,
                "limit_utilization": limit_rows,
                "counterparty_limit_utilization": cpty_limit_rows,
                "concentration_counterparties": cpty_conc,
                "concentration_products": prod_conc,
                "assetclass_currency": matrix_rows,
                "exposure_trend": trend_rows,
                "product_sparklines": sparklines,
            }
        finally:
            conn.close()

    @app.get("/api/exceptions")
    def list_exceptions(user: dict[str, Any] = Depends(require_role("Viewer"))) -> dict[str, Any]:
        conn = get_conn()
        try:
            rows = _rows_to_dicts(
                conn.execute(
                    """
                    SELECT e.exception_id, e.run_id, e.check_id, r.rule_name, e.as_of_date, e.status,
                           e.owner, e.comment, e.waiver_reason, e.waiver_expiry, e.created_at, e.updated_at
                    FROM exceptions AS e
                    LEFT JOIN dq_rules AS r ON r.rule_id = e.check_id
                    ORDER BY e.updated_at DESC;
                    """
                ).fetchall()
            )
            return {"exceptions": rows}
        finally:
            conn.close()

    @app.get("/api/exceptions/{exception_id}/history")
    def get_exception_history(
        exception_id: str,
        user: dict[str, Any] = Depends(require_role("Viewer")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            exc_row = conn.execute(
                "SELECT * FROM exceptions WHERE exception_id = ?;",
                (exception_id,),
            ).fetchone()
            if not exc_row:
                raise HTTPException(status_code=404, detail=f"Exception {exception_id} not found.")
            hist = _rows_to_dicts(
                conn.execute(
                    """
                    SELECT history_id, exception_id, previous_status, new_status, changed_by,
                           comment, waiver_reason, waiver_expiry, changed_at
                    FROM exception_history
                    WHERE exception_id = ?
                    ORDER BY history_id DESC;
                    """,
                    (exception_id,),
                ).fetchall()
            )
            return {"exception": dict(exc_row), "history": hist}
        finally:
            conn.close()

    @app.post("/api/exceptions/{exception_id}/action")
    def act_on_exception(
        exception_id: str,
        payload: ExceptionActionRequest,
        user: dict[str, Any] = Depends(require_role("Analyst")),
    ) -> dict[str, Any]:
        status_map = {
            "acknowledge": "ACKNOWLEDGED",
            "resolve": "RESOLVED",
            "waive": "WAIVED",
        }
        new_status = status_map[payload.action]
        if new_status == "WAIVED" and not (payload.waiver_reason and payload.waiver_reason.strip()):
            raise HTTPException(status_code=400, detail="waiver_reason is required when waiving an exception.")

        now_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        actor = payload.changed_by or user["username"]
        conn = get_conn()
        try:
            exc_row = conn.execute(
                "SELECT * FROM exceptions WHERE exception_id = ?;",
                (exception_id,),
            ).fetchone()
            if not exc_row:
                raise HTTPException(status_code=404, detail=f"Exception {exception_id} not found.")

            prev_status = exc_row["status"]
            new_owner = payload.owner if payload.owner is not None else exc_row["owner"]
            conn.execute(
                """
                UPDATE exceptions
                SET status = ?,
                    owner = ?,
                    comment = ?,
                    waiver_reason = ?,
                    waiver_expiry = ?,
                    updated_at = ?
                WHERE exception_id = ?;
                """,
                (
                    new_status,
                    new_owner,
                    payload.comment if payload.comment is not None else exc_row["comment"],
                    payload.waiver_reason if new_status == "WAIVED" else exc_row["waiver_reason"],
                    payload.waiver_expiry if new_status == "WAIVED" else exc_row["waiver_expiry"],
                    now_ts,
                    exception_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO exception_history (
                    exception_id, previous_status, new_status, changed_by, comment, waiver_reason, waiver_expiry, changed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    exception_id,
                    prev_status,
                    new_status,
                    actor,
                    payload.comment,
                    payload.waiver_reason if new_status == "WAIVED" else None,
                    payload.waiver_expiry if new_status == "WAIVED" else None,
                    now_ts,
                ),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM exceptions WHERE exception_id = ?;", (exception_id,)).fetchone()
            return {"exception": dict(updated)}
        finally:
            conn.close()

    @app.post("/api/publish")
    def publish_report(
        payload: PublishRequest,
        user: dict[str, Any] = Depends(require_role("Analyst")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            dq_rows = conn.execute(
                """
                SELECT check_id, severity, status, run_timestamp
                FROM dq_check_results
                WHERE run_id = ?;
                """,
                (payload.run_id,),
            ).fetchall()
            if not dq_rows:
                raise HTTPException(status_code=404, detail=f"Run {payload.run_id} not found.")

            run_ts = dq_rows[0]["run_timestamp"]
            crit_checks = [r["check_id"] for r in dq_rows if r["status"] == "FAIL" and r["severity"] == "CRITICAL"]
            crit_count = len(crit_checks)

            waived_cnt = 0
            if crit_checks:
                placeholders = ",".join("?" for _ in crit_checks)
                waived_cnt = conn.execute(
                    f"""
                    SELECT COUNT(DISTINCT check_id)
                    FROM exceptions
                    WHERE check_id IN ({placeholders})
                      AND status = 'WAIVED'
                      AND (waiver_expiry IS NULL OR waiver_expiry >= DATE('now'));
                    """,
                    crit_checks,
                ).fetchone()[0]

            if crit_count > 0:
                if user["role"] != "Admin":
                    raise HTTPException(
                        status_code=403,
                        detail="CRITICAL DQ checks failed. Publishing requires Admin approval.",
                    )
                if not payload.approval_reason or not payload.approval_reason.strip():
                    raise HTTPException(
                        status_code=400,
                        detail="CRITICAL DQ checks failed. An approval_reason is required to publish with waivers.",
                    )
                pub_status = "PUBLISHED_WITH_WAIVERS"
            else:
                pub_status = "PUBLISHED"

            pub_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            existing_pub = conn.execute(
                "SELECT publication_id FROM report_publications WHERE run_id = ?;",
                (payload.run_id,),
            ).fetchone()
            if existing_pub:
                conn.execute(
                    """
                    UPDATE report_publications
                    SET publish_status = ?,
                        critical_fail_count = ?,
                        waived_critical_count = ?,
                        approved_by = ?,
                        approval_reason = ?,
                        published_at = ?
                    WHERE run_id = ?;
                    """,
                    (
                        pub_status,
                        crit_count,
                        waived_cnt,
                        user["username"],
                        payload.approval_reason,
                        pub_ts,
                        payload.run_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO report_publications (
                        publication_id, run_id, as_of_date, publish_status,
                        critical_fail_count, waived_critical_count, approved_by, approval_reason, published_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (
                        f"PUB-{payload.run_id}",
                        payload.run_id,
                        dt.date.today().isoformat(),
                        pub_status,
                        crit_count,
                        waived_cnt,
                        user["username"],
                        payload.approval_reason,
                        pub_ts,
                    ),
                )
            conn.commit()
            _refresh_published_exports(conn, payload.run_id, run_ts)
            pub = conn.execute(
                "SELECT * FROM report_publications WHERE run_id = ?;",
                (payload.run_id,),
            ).fetchone()
            return {"publication": dict(pub)}
        finally:
            conn.close()

    @app.get("/api/admin/rules")
    def get_admin_rules(user: dict[str, Any] = Depends(require_role("Viewer"))) -> dict[str, Any]:
        conn = get_conn()
        try:
            rules = _rows_to_dicts(conn.execute("SELECT * FROM dq_rules ORDER BY rule_id;").fetchall())
            prod_th = _rows_to_dicts(
                conn.execute(
                    """
                    SELECT p.product_id, p.product_name, p.asset_class,
                           pdt.dod_threshold_pct, pdt.updated_by, pdt.updated_at
                    FROM dim_product AS p
                    LEFT JOIN product_dod_thresholds AS pdt ON pdt.product_id = p.product_id
                    ORDER BY p.product_id;
                    """
                ).fetchall()
            )
            cfg = dict(
                conn.execute(
                    "SELECT as_of_date, lookback_days, dod_threshold_pct, base_currency, config_version FROM pipeline_config WHERE config_id = 1;"
                ).fetchone()
            )
            prod_limits = _rows_to_dicts(
                conn.execute(
                    """
                    SELECT rl.limit_id, rl.product_id, p.product_name, rl.limit_amount, rl.effective_from, rl.effective_to
                    FROM risk_limits AS rl
                    INNER JOIN dim_product AS p ON p.product_id = rl.product_id
                    ORDER BY rl.product_id, rl.effective_from DESC;
                    """
                ).fetchall()
            )
            cpty_limits = _rows_to_dicts(
                conn.execute(
                    """
                    SELECT cl.limit_id, cl.counterparty_id, c.counterparty_name, cl.limit_amount, cl.effective_from, cl.effective_to
                    FROM counterparty_limits AS cl
                    INNER JOIN dim_counterparty AS c ON c.counterparty_id = cl.counterparty_id
                    ORDER BY cl.counterparty_id, cl.effective_from DESC;
                    """
                ).fetchall()
            )
            return {
                "config": cfg,
                "rules": rules,
                "product_thresholds": prod_th,
                "risk_limits": prod_limits,
                "counterparty_limits": cpty_limits,
            }
        finally:
            conn.close()

    @app.put("/api/admin/rules/{rule_id}")
    def update_dq_rule(
        rule_id: str,
        payload: DqRuleUpdateRequest,
        user: dict[str, Any] = Depends(require_role("Admin")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            existing = conn.execute("SELECT rule_id FROM dq_rules WHERE rule_id = ?;", (rule_id,)).fetchone()
            if not existing:
                raise HTTPException(status_code=404, detail=f"Rule {rule_id} not found.")
            new_ver = _bump_config_version(conn)
            now_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute(
                """
                UPDATE dq_rules
                SET enabled = ?,
                    severity = ?,
                    threshold_value = ?,
                    parameters_json = COALESCE(?, parameters_json),
                    config_version = ?,
                    updated_by = ?,
                    updated_at = ?
                WHERE rule_id = ?;
                """,
                (
                    1 if payload.enabled else 0,
                    payload.severity,
                    payload.threshold_value,
                    payload.parameters_json,
                    new_ver,
                    user["username"],
                    now_ts,
                    rule_id,
                ),
            )
            conn.commit()
            rule = conn.execute("SELECT * FROM dq_rules WHERE rule_id = ?;", (rule_id,)).fetchone()
            return {"rule": dict(rule), "config_version": new_ver}
        finally:
            conn.close()

    @app.put("/api/admin/product-thresholds/{product_id}")
    def upsert_product_threshold(
        product_id: str,
        payload: ProductThresholdUpdateRequest,
        user: dict[str, Any] = Depends(require_role("Admin")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            prod = conn.execute("SELECT product_id FROM dim_product WHERE product_id = ?;", (product_id,)).fetchone()
            if not prod:
                raise HTTPException(status_code=404, detail=f"Product {product_id} not found.")
            new_ver = _bump_config_version(conn)
            now_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute(
                """
                INSERT INTO product_dod_thresholds (product_id, dod_threshold_pct, updated_by, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(product_id) DO UPDATE SET
                    dod_threshold_pct = excluded.dod_threshold_pct,
                    updated_by        = excluded.updated_by,
                    updated_at        = excluded.updated_at;
                """,
                (product_id, payload.dod_threshold_pct, user["username"], now_ts),
            )
            conn.commit()
            return {"product_id": product_id, "dod_threshold_pct": payload.dod_threshold_pct, "config_version": new_ver}
        finally:
            conn.close()

    @app.post("/api/admin/risk-limits")
    def upsert_product_limit(
        payload: LimitUpsertRequest,
        user: dict[str, Any] = Depends(require_role("Admin")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO risk_limits (product_id, limit_amount, effective_from, effective_to)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(product_id, effective_from) DO UPDATE SET
                    limit_amount = excluded.limit_amount,
                    effective_to = excluded.effective_to;
                """,
                (payload.entity_id, payload.limit_amount, payload.effective_from, payload.effective_to),
            )
            conn.commit()
            return {"status": "saved", "product_id": payload.entity_id, "effective_from": payload.effective_from}
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.post("/api/admin/counterparty-limits")
    def upsert_counterparty_limit(
        payload: LimitUpsertRequest,
        user: dict[str, Any] = Depends(require_role("Admin")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            conn.execute(
                """
                INSERT INTO counterparty_limits (counterparty_id, limit_amount, effective_from, effective_to)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(counterparty_id, effective_from) DO UPDATE SET
                    limit_amount = excluded.limit_amount,
                    effective_to = excluded.effective_to;
                """,
                (payload.entity_id, payload.limit_amount, payload.effective_from, payload.effective_to),
            )
            conn.commit()
            return {"status": "saved", "counterparty_id": payload.entity_id, "effective_from": payload.effective_from}
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

    @app.get("/api/dq-trends")
    def get_dq_trends(user: dict[str, Any] = Depends(require_role("Viewer"))) -> dict[str, Any]:
        conn = get_conn()
        try:
            history = _rows_to_dicts(
                conn.execute(
                    "SELECT run_id, run_date, run_timestamp, config_version, pass_count, fail_count, critical_fails, pass_rate_pct FROM v_dq_pass_rate_history;"
                ).fetchall()
            )
            trends = _rows_to_dicts(
                conn.execute(
                    "SELECT check_id, check_name, run_count, fail_runs, avg_failed_rows, max_failed_rows, check_pass_rate_pct FROM v_dq_check_trends;"
                ).fetchall()
            )
            return {"history": history, "check_trends": trends}
        finally:
            conn.close()

    @app.get("/api/compare-dates")
    def compare_dates(
        date_a: str = Query(...),
        date_b: str = Query(...),
        user: dict[str, Any] = Depends(require_role("Viewer")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            report_queries = parse_named_sql(SQL_DIR / "04_reports.sql")
            rows = _rows_to_dicts(
                conn.execute(report_queries["rpt_compare_dates"], {"date_a": date_a, "date_b": date_b}).fetchall()
            )
            total_a = round(sum(float(r["exposure_a"]) for r in rows), 2)
            total_b = round(sum(float(r["exposure_b"]) for r in rows), 2)
            return {
                "date_a": date_a,
                "date_b": date_b,
                "total_exposure_a": total_a,
                "total_exposure_b": total_b,
                "total_diff": round(total_b - total_a, 2),
                "rows": rows,
            }
        finally:
            conn.close()

    @app.get("/api/product-trend/{product_id}")
    def get_product_trend(
        product_id: str,
        user: dict[str, Any] = Depends(require_role("Viewer")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            rows = _rows_to_dicts(
                conn.execute(
                    """
                    SELECT
                        r.as_of_date,
                        r.product_id,
                        r.product_name,
                        r.asset_class,
                        r.total_exposure,
                        r.rolling_5d_avg,
                        r.rolling_5d_max,
                        d.abs_change,
                        d.pct_change,
                        d.move_status
                    FROM v_rolling_exposure AS r
                    LEFT JOIN v_dod_change AS d
                        ON d.as_of_date = r.as_of_date AND d.product_id = r.product_id
                    WHERE r.product_id = ?
                    ORDER BY r.as_of_date ASC;
                    """,
                    (product_id,),
                ).fetchall()
            )
            if not rows:
                raise HTTPException(status_code=404, detail=f"No trend data found for {product_id}")
            return {"product_id": product_id, "series": rows}
        finally:
            conn.close()

    @app.get("/api/dq-drilldown/{check_id}")
    def get_dq_drilldown(
        check_id: str,
        page: int = Query(default=1, ge=1),
        page_size: int = Query(default=50, ge=1, le=MAX_DRILLDOWN_PAGE_SIZE),
        limit: int | None = Query(default=None, ge=1, le=MAX_DRILLDOWN_PAGE_SIZE),
        user: dict[str, Any] = Depends(require_role("Viewer")),
    ) -> dict[str, Any]:
        cid = check_id.upper()
        dq_queries = parse_named_sql(SQL_DIR / "03_dq_checks.sql")
        if cid not in dq_queries or not cid.startswith("DQ"):
            raise HTTPException(status_code=404, detail=f"Unknown DQ check id: {check_id}")

        eff_page_size = min(MAX_DRILLDOWN_PAGE_SIZE, limit if limit is not None else page_size)
        offset = (page - 1) * eff_page_size

        conn = get_conn()
        try:
            raw_sql = dq_queries[cid].strip()
            # Strip trailing section comment lines so trailing ';' is removed cleanly
            lines = raw_sql.splitlines()
            while lines and (not lines[-1].strip() or lines[-1].strip().startswith("--")):
                lines.pop()
            sql_body = "\n".join(lines).rstrip().rstrip(";")
            total_rows = int(conn.execute(f"SELECT COUNT(*) FROM ({sql_body});").fetchone()[0])
            wrapped = f"SELECT * FROM ({sql_body}) LIMIT ? OFFSET ?;"
            cur = conn.execute(wrapped, (eff_page_size, offset))
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = [dict(zip(cols, row)) for row in cur.fetchall()]
            total_pages = max(1, (total_rows + eff_page_size - 1) // eff_page_size)
            return {
                "check_id": cid,
                "business_impact": DQ_DESCRIPTIONS.get(cid, ""),
                "sql_preview": sql_body,
                "columns": cols,
                "rows": rows,
                "returned_count": len(rows),
                "total_rows": total_rows,
                "page": page,
                "page_size": eff_page_size,
                "total_pages": total_pages,
                "limit": eff_page_size,
            }
        finally:
            conn.close()

    @app.post("/api/upload")
    async def upload_dataset(
        request: Request,
        dataset_type: str = Form(...),
        file: UploadFile = File(...),
        loaded_by: str | None = Form(default=None),
        run_after: bool = Form(default=True),
        threshold: float = Form(default=10.0),
        user: dict[str, Any] = Depends(require_role("Analyst")),
        _: None = Depends(enforce_rate_limit),
    ) -> dict[str, Any]:
        raw_bytes = await file.read()
        if not raw_bytes:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        conn = get_conn()
        try:
            load_result = ingest_bytes(
                conn,
                dataset_type=dataset_type,
                file_name=Path(file.filename or f"{dataset_type}.csv").name,
                raw_bytes=raw_bytes,
                loaded_by=loaded_by or user["username"],
            )
        except (IngestionError, sqlite3.Error) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            conn.close()

        pipeline_exit: int | None = None
        if run_after:
            if not pipeline_lock.acquire(blocking=False):
                raise HTTPException(status_code=409, detail="A pipeline job is already running.")
            try:
                pipeline_exit = run_pipeline(
                    db_path=app.state.db_path,
                    threshold=threshold,
                    export_dir=app.state.export_dir,
                    skip_load=True,
                )
            finally:
                pipeline_lock.release()
        return {
            "upload": load_result,
            "pipeline_exit_code": pipeline_exit,
            "overall_dq_status": ("FAIL" if pipeline_exit == 1 else "PASS") if pipeline_exit is not None else None,
        }

    @app.post("/api/inbox/scan")
    def trigger_inbox_scan(
        threshold: float = Query(default=10.0, ge=0.0, le=100.0),
        run_after: bool = Query(default=True),
        user: dict[str, Any] = Depends(require_role("Analyst")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            results = scan_inbox_folder(conn, inbox_dir=Path(app.state.inbox_dir), loaded_by=user["username"])
        finally:
            conn.close()

        loaded_any = any(r.get("status") == "loaded" for r in results)
        pipeline_exit: int | None = None
        if run_after and loaded_any:
            if not pipeline_lock.acquire(blocking=False):
                raise HTTPException(status_code=409, detail="A pipeline job is already running.")
            try:
                pipeline_exit = run_pipeline(
                    db_path=app.state.db_path,
                    threshold=threshold,
                    export_dir=app.state.export_dir,
                    skip_load=True,
                )
            finally:
                pipeline_lock.release()
        return {
            "files": results,
            "loaded_count": sum(1 for r in results if r.get("status") == "loaded"),
            "error_count": sum(1 for r in results if r.get("status") == "error"),
            "pipeline_exit_code": pipeline_exit,
        }

    @app.post("/api/config/threshold")
    def update_threshold(
        payload: ThresholdUpdateRequest,
        user: dict[str, Any] = Depends(require_role("Analyst")),
    ) -> dict[str, Any]:
        conn = get_conn()
        try:
            conn.execute(
                "UPDATE pipeline_config SET dod_threshold_pct = ? WHERE config_id = 1;",
                (payload.threshold,),
            )
            conn.commit()
            return {"threshold": payload.threshold, "status": "updated"}
        finally:
            conn.close()

    def _execute_pipeline_job(job_id: str, payload: PipelineRunRequest) -> int | None:
        conn = get_conn()
        try:
            conn.execute(
                "UPDATE pipeline_jobs SET status = 'RUNNING' WHERE job_id = ?;",
                (job_id,),
            )
            conn.commit()
        finally:
            conn.close()

        try:
            exit_code = run_pipeline(
                db_path=app.state.db_path,
                threshold=payload.threshold,
                export_dir=app.state.export_dir,
                rows=payload.rows,
                clean_data=payload.clean_data,
                skip_load=not payload.generate_demo,
            )
            fin_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn = get_conn()
            try:
                conn.execute(
                    "UPDATE pipeline_jobs SET status = 'SUCCEEDED', exit_code = ?, finished_at = ? WHERE job_id = ?;",
                    (exit_code, fin_ts, job_id),
                )
                conn.commit()
            finally:
                conn.close()
            return exit_code
        except Exception as exc:
            fin_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn = get_conn()
            try:
                conn.execute(
                    "UPDATE pipeline_jobs SET status = 'FAILED', finished_at = ?, error_message = ? WHERE job_id = ?;",
                    (fin_ts, str(exc), job_id),
                )
                conn.commit()
            finally:
                conn.close()
            raise
        finally:
            pipeline_lock.release()

    @app.post("/api/pipeline/run")
    def trigger_pipeline(
        request: Request,
        payload: PipelineRunRequest,
        user: dict[str, Any] = Depends(require_role("Analyst")),
        _: None = Depends(enforce_rate_limit),
    ) -> JSONResponse:
        if payload.generate_demo and not is_demo_enabled():
            raise HTTPException(
                status_code=403,
                detail="Synthetic demo data generation is disabled. Set DEMO_MODE=true or upload real files.",
            )

        if not pipeline_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="A pipeline job is already running.")

        job_id = f"JOB-{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
        start_ts = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn = get_conn()
        try:
            conn.execute(
                "INSERT INTO pipeline_jobs (job_id, status, triggered_by, started_at) VALUES (?, 'QUEUED', ?, ?);",
                (job_id, user["username"], start_ts),
            )
            conn.commit()
        except Exception:
            pipeline_lock.release()
            raise
        finally:
            conn.close()

        if payload.async_job:
            worker = threading.Thread(
                target=_execute_pipeline_job,
                args=(job_id, payload),
                daemon=True,
            )
            worker.start()
            return JSONResponse(
                status_code=202,
                content={
                    "job_id": job_id,
                    "status": "QUEUED",
                    "generated_demo": payload.generate_demo,
                    "threshold": payload.threshold,
                },
            )

        exit_code = _execute_pipeline_job(job_id, payload)
        return JSONResponse(
            status_code=200,
            content={
                "job_id": job_id,
                "status": "SUCCEEDED",
                "exit_code": exit_code,
                "overall_dq_status": "FAIL" if exit_code == 1 else "PASS",
                "generated_demo": payload.generate_demo,
                "threshold": payload.threshold,
            },
        )

    @app.get("/api/jobs/{job_id}")
    def get_job_status(
        job_id: str,
        user: dict[str, Any] = Depends(require_role("Viewer")),
    ) -> dict[str, Any]:
        conn = None
        try:
            conn = get_conn()
            row = conn.execute("SELECT * FROM pipeline_jobs WHERE job_id = ?;", (job_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail=f"Job {job_id} not found.")
            return {"job": dict(row)}
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower():
                return {"job": {"job_id": job_id, "status": "RUNNING"}}
            raise
        finally:
            if conn is not None:
                conn.close()

    @app.get("/api/export/{filename:path}")
    def download_export(
        filename: str,
        user: dict[str, Any] = Depends(require_role("Viewer")),
    ) -> FileResponse:
        if filename not in ALLOWED_EXPORT_FILES:
            raise HTTPException(status_code=404, detail="Report file not available.")
        export_root = Path(app.state.export_dir).resolve()
        file_path = (export_root / filename).resolve()
        if file_path.parent != export_root or not file_path.exists():
            raise HTTPException(status_code=404, detail="Report file has not been generated yet.")
        return FileResponse(path=str(file_path), filename=filename)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("APP_HOST", "127.0.0.1")
    port = int(os.environ.get("APP_PORT", "8000"))
    uvicorn.run("app:app", host=host, port=port, reload=False)

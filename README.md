# Risk Data Validation and Reporting

**Live GitHub Pages Demo (Static Browser Mode)**: https://kovid1805.github.io/Risk_Data_Validation_and_Reporting/

A **SQL-first** financial risk operations QA, governance, and reporting platform. All validation checks (`DQ01`–`DQ11`), FX base-currency conversion, quarantine routing, reconciliation bridge math, exception tracking, and analytical reporting live in `sql/*.sql`, orchestrated by a thin Python pipeline runner (`run_pipeline.py`), APScheduler automation (`scheduler.py`), and a Carbon-Teal dark FastAPI dashboard (`app.py`).

---

## Documentation & Runbooks
- [User Guide](docs/user_guide.md) — RBAC roles (`Viewer` / `Analyst` / `Admin`), file uploads, `inbox/`, exception waivers, and publish gate.
- [Data Dictionary](docs/data_dictionary.md) — Schema reference for all tables (`stg_positions`, `fact_positions`, `quarantine_positions`, `fx_rates`, `load_runs`, `exceptions`, `report_publications`, `dq_rules`, `users`).
- [DQ Rules Catalog & Remediation Runbook](docs/dq_rules_runbook.md) — Detailed rules catalog and "what to do when it fails" operational playbooks for `DQ01`–`DQ11`.

---

## Web Terminal Preview

| QA Gate, Reconciliation Bridge & Drill-Down | Limits & Concentration Pareto |
| --- | --- |
| ![QA Gate & Audit](docs/screenshots/dq_audit.png) | ![Limits & Counterparties](docs/screenshots/limits_pareto.png) |

---

## Architecture & Data Flow

1. **Real-Data Ingestion (`ingest.py`, `mapping.yaml`, `inbox/`)**: Accepts CSV/XLSX uploads via `POST /api/upload` or automatic `inbox/` folder scans for `positions`, `products`, `counterparties`, `risk_limits`, and `fx_rates`. Rejects missing required columns explicitly, computes SHA-256 hashes in `load_runs`, enforces **idempotency per `as_of_date`**, and tags every row with `load_id` and `source_row_number`.
2. **Pre-Promotion DQ Suite (`sql/03_dq_checks.sql`)**: Runs `DQ01`–`DQ09` + `DQ11` against unconstrained `stg_positions` using dynamic rule severities/thresholds from `dq_rules` and logs `PASS`/`FAIL` audit rows stamped with `config_version`.
3. **FX Conversion, Deterministic Deduplication & Quarantine (`sql/02_load_staging.sql`)**: Converts exposures to `pipeline_config.base_currency` via `fx_rates`, promotes clean rows to `fact_positions`, promotes only the earliest deterministic row for `EXACT_DUPLICATE` keys, and routes **all** copies of `CONFLICTING_DUPLICATE` keys plus all other defects to `quarantine_positions` with an explicit `reason_code`.
4. **Reconciliation Bridge (`DQ10`, `v_reconciliation_bridge`)**: Proves `Staging = Promoted + Quarantined (by reason)` with `UNEXPLAINED_VARIANCE = 0.00`.
5. **Exceptions & Publish Gate**: Failures auto-open `OPEN` records in `exceptions` (transitionable to `ACKNOWLEDGED`, `RESOLVED`, or `WAIVED` with immutable `exception_history`). Reports start in `DRAFT`; publishing with any `CRITICAL` failure requires **Admin** approval and a written reason (`PUBLISHED_WITH_WAIVERS`).
6. **Analytical Views & Exports (`sql/05_views.sql`, `sql/04_reports.sql`)**: Exports CSV reports and a styled multi-tab Excel workbook (`reports/risk_report.xlsx` including `Summary` with `publish_status` and `Reconciliation_Bridge`).

---

## Data Model

```mermaid
erDiagram
    dim_product ||--o{ fact_positions : "product_id"
    dim_product ||--o{ risk_limits : "product_id"
    dim_counterparty ||--o{ fact_positions : "counterparty_id"
    dim_counterparty ||--o{ counterparty_limits : "counterparty_id"
    fx_rates }o..o{ fact_positions : "exposure_base"
    load_runs ||--o{ stg_positions : "load_id"
    stg_positions }o..o{ fact_positions : "promoted clean"
    stg_positions }o..o{ quarantine_positions : "rejected with reason_code"
    dq_check_results ||--o{ exceptions : "check_id"
    exceptions ||--o{ exception_history : "exception_id"
```

---

## Project Layout

```text
risk_validation/
├── sql/
│   ├── 01_schema.sql          # SQLite DDL, migrations, RBAC users, effective-dated limits
│   ├── 02_load_staging.sql    # FX conversion, deterministic dedup, quarantine routing
│   ├── 03_dq_checks.sql       # DQ01-DQ11 checks, roll-ups, exception/publish init
│   ├── 04_reports.sql         # Named report extraction queries & EXPLAIN QUERY PLAN
│   ├── 05_views.sql           # Base-currency analytical views & 30-day DQ trends
│   └── postgres/              # Native PostgreSQL dialect SQL files
├── docs/                      # User guide, data dictionary, runbook, screenshots
├── inbox/                     # Watched drop folder (processed/ & rejected/ archive)
├── templates/                 # Downloadable CSV templates
├── tests/                     # 39 pytest unit, ingestion, governance & security tests
├── static/                    # Carbon-Teal dark UI (index.html, styles.css, app.js)
├── app.py                     # Hardened FastAPI server (RBAC, rate limits, async jobs, /health)
├── auth.py                    # bcrypt + HS256 JWT auth & RBAC role helpers
├── ingest.py                  # CSV/XLSX parser, mapping.yaml validator, inbox scanner
├── migrations.py              # schema_migrations version tracker
├── scheduler.py               # APScheduler daily/inbox jobs, freshness, SMTP/webhook alerts
├── logging_config.py          # Structured JSON logger
├── run_pipeline.py            # Thin SQL CLI runner & Excel/CSV exporter
├── generate_sample_data.py    # Synthetic generator + injected_issues.json (DEMO_MODE)
├── mapping.yaml               # Canonical column aliases
├── Dockerfile                 # Non-root container build with /health check
├── docker-compose.yml         # App + PostgreSQL 16 service stack
├── .env.example               # Environment configuration template
└── requirements.txt           # Pinned package dependencies
```

---

## How to Run

```powershell
# 1. Install pinned dependencies
pip install -r requirements.txt

# 2. Launch the secured Web Terminal (binds 127.0.0.1:8000 by default)
#    Set DEMO_MODE=true to enable synthetic demo generation & banner
uvicorn app:app --host 127.0.0.1 --port 8000

# 3. Run CLI pipeline (~100,000 rows synthetic QA run)
python run_pipeline.py --db risk_data.db --export-dir reports --threshold 10.0

# 4. Scan inbox/ real feeds and run validation
python run_pipeline.py --db risk_data.db --scan-inbox --export-dir reports

# 5. Start APScheduler daemon (daily EOD + inbox watcher + alerts)
python scheduler.py

# 6. Run full pytest suite (39 tests)
pytest -v

# 7. Docker Compose (App + PostgreSQL)
docker compose up --build
```

---

## Benchmark & Machine Specs

**Test Machine**:
- **CPU**: 13th Gen Intel(R) Core(TM) i5-13450HX (10 cores / 16 logical processors)
- **RAM**: 15.71 GB
- **OS**: Microsoft Windows NT 10.0.26300.0
- **Runtime**: Python `3.12.16`, SQLite `3.54.1`

**100,000-Row Pipeline Run** (`99,702` staging rows → `99,458` promoted, `244` quarantined):
- **Total Runtime**: **`12.40s`** (`1_schema_setup: 0.033s`, `2_load_staging: 3.103s`, `3_dq_pre_promote: 1.480s`, `4_promote_clean_rows: 4.902s`, `5_dq_post_promote: 0.019s`, `6_build_views: 0.005s`, `7_query_reports: 0.196s`, `8_export_reports: 2.599s`)

**1,000,000-Row Benchmark** (`995,802` staging rows → `994,808` promoted, `994` quarantined):
- **Total Runtime**: **`130.41s`** (`1_schema_setup: 0.025s`, `2_load_staging: 31.020s`, `3_dq_pre_promote: 24.052s`, `4_promote_clean_rows: 64.827s`, `5_dq_post_promote: 2.538s`, `6_build_views: 0.005s`, `7_query_reports: 4.612s`, `8_export_reports: 3.069s`)

---

## Limitations
- **Default Storage Engine**: The application runtime (`app.py`, `run_pipeline.py`, `ingest.py`) executes against SQLite by default; `sql/postgres/` provides the PostgreSQL DDL/query dialect and `docker-compose.yml` provisions PostgreSQL 16, but full runtime driver switching (`psycopg`) is not yet wired into `app.py`.
- **Single-Node Locking & Rate Limiting**: Pipeline concurrency lock (`threading.Lock`) and sliding-window rate limiting are in-process, suitable for single-instance deployments rather than multi-worker horizontal scaling without Redis/distributed locks.
- **No Built-In User Management UI**: Default `Viewer`, `Analyst`, and `Admin` accounts are seeded from environment variables (`VIEWER_PASSWORD`, `ANALYST_PASSWORD`, `ADMIN_PASSWORD`); creating/rotating users dynamically requires direct database updates.
- **Static FX Spot Lookup**: FX conversion uses exact `(as_of_date, from_currency, to_currency)` matches in `fx_rates` rather than carry-forward/prior-day interpolation when a rate is missing (missing rates intentionally trigger `DQ11` and quarantine).

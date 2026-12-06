# Risk Data Validation and Reporting

A **SQL-first** financial risk operations QA and reporting pipeline. All data quality validation, clean-row promotion, reconciliation, and analytical exposure reporting live in `sql/*.sql`, orchestrated by a thin Python runner (`run_pipeline.py`) that logs audit evidence and exports CSV and formatted Excel reports.

---

## Architecture & Data Flow

1. **Schema & Config (`sql/01_schema.sql`)**: Creates reference dimensions (`dim_product`, `dim_counterparty`, `risk_limits`), unconstrained raw staging (`stg_positions`), constrained analytical fact storage (`fact_positions`), audit logging (`dq_check_results`), and single-row runtime configuration (`pipeline_config`).
2. **Staging Ingestion (`generate_sample_data.py`)**: Loads realistic multi-asset position data (and deliberate anomalies) into `stg_positions`.
3. **Pre-Promotion Data Quality (`sql/03_dq_checks.sql`)**: Executes `DQ01`–`DQ09` on `stg_positions` and records `PASS`/`FAIL` audit rows in `dq_check_results`.
4. **Clean-Row Promotion (`sql/02_load_staging.sql`)**: Deduplicates `(position_id, as_of_date)` keys and promotes only records satisfying every domain, null, and foreign-key rule into `fact_positions`.
5. **Post-Promotion Reconciliation (`sql/03_dq_checks.sql`)**: Executes `DQ10` to reconcile total staging exposure vs promoted fact exposure.
6. **Analytical Views & Reports (`sql/05_views.sql`, `sql/04_reports.sql`)**: Builds risk views and exports CSV files plus a styled multi-tab Excel workbook (`reports/risk_report.xlsx`).

---

## Data Model

```mermaid
erDiagram
    dim_product ||--o{ fact_positions : "product_id"
    dim_product ||--|| risk_limits : "product_id"
    dim_counterparty ||--o{ fact_positions : "counterparty_id"
    stg_positions }o..o{ fact_positions : "validated & promoted"

    dim_product {
        TEXT product_id PK
        TEXT product_name
        TEXT asset_class
        TEXT currency
    }

    dim_counterparty {
        TEXT counterparty_id PK
        TEXT counterparty_name
        TEXT rating
        TEXT country
    }

    risk_limits {
        TEXT product_id PK,FK
        REAL limit_amount
    }

    stg_positions {
        TEXT position_id "Unconstrained"
        TEXT as_of_date
        TEXT product_id
        TEXT counterparty_id
        REAL notional
        REAL market_value
        REAL exposure
        TEXT currency
        TEXT status
    }

    fact_positions {
        TEXT position_id PK
        TEXT as_of_date PK
        TEXT product_id FK
        TEXT counterparty_id FK
        REAL notional
        REAL market_value
        REAL exposure
        TEXT currency
        TEXT status
    }

    dq_check_results {
        TEXT run_id PK
        TEXT check_id PK
        TEXT run_timestamp
        TEXT check_name
        TEXT severity
        TEXT status
        INTEGER failed_row_count
        TEXT details
    }
```

---

## Project Layout

```text
risk_validation/
├── sql/
│   ├── 01_schema.sql          # DDL, constraints, pipeline_config, covering indexes
│   ├── 02_load_staging.sql    # Staging summary & clean-row promotion SQL
│   ├── 03_dq_checks.sql       # DQ01-DQ10 checks + pre/post roll-up inserts
│   ├── 04_reports.sql         # Named report extraction queries & EXPLAIN QUERY PLAN
│   └── 05_views.sql           # Analytical risk views
├── tests/
│   ├── test_dq_checks.py      # Unit tests for DQ01-DQ10 + clean/empty edge cases
│   └── test_reports.py        # Unit tests for DoD, limits, movers, concentration, rolling
├── reports/                   # Generated CSVs and risk_report.xlsx
├── generate_sample_data.py    # Realistic sample generator + 1M-row benchmark mode
├── run_pipeline.py            # Thin SQL runner, console summary, CSV/Excel exporter
├── requirements.txt
└── README.md
```

---

## Data Quality Checks (`sql/03_dq_checks.sql`)

| ID | Check Name | Severity | Stage | Description |
| --- | --- | --- | --- | --- |
| `DQ01` | Null Check on Critical Columns | `CRITICAL` | Pre-promote | Flags `NULL` or blank values in `position_id`, `as_of_date`, `product_id`, `counterparty_id`, or `exposure`. |
| `DQ02` | Duplicate Positions | `CRITICAL` | Pre-promote | Flags duplicate `(position_id, as_of_date)` keys, returning all copies and `copy_count`. |
| `DQ03` | Negative Monetary Values | `CRITICAL` | Pre-promote | Flags negative `notional`, `market_value`, or `exposure`. |
| `DQ04` | Orphan Dimension Keys | `CRITICAL` | Pre-promote | Flags `product_id` or `counterparty_id` missing from `dim_product` / `dim_counterparty`. |
| `DQ05` | Missing Business Days | `WARNING` | Pre-promote | Uses a recursive calendar CTE to detect missing weekdays between min/max staging dates (excluding weekends). |
| `DQ06` | Stale or Future Dates | `WARNING` | Pre-promote | Flags `as_of_date` after `pipeline_config.as_of_date` or older than `lookback_days`. |
| `DQ07` | Exposure Outliers | `WARNING` | Pre-promote | Flags exposures `> 3` standard deviations from the product mean or `> 50%` day-over-day jump. |
| `DQ08` | Invalid Currency or Status | `CRITICAL` | Pre-promote | Flags unsupported ISO currency codes or invalid lifecycle statuses (`ACTIVE`, `SETTLED`, `MATURED`, `CANCELLED`). |
| `DQ09` | Daily Completeness | `WARNING` | Pre-promote | Compares daily row count against trailing 5-day average (`ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING`), flagging drops `> 20%`. |
| `DQ10` | Staging vs Fact Reconciliation | `CRITICAL` | Post-promote | Reconciles total staging exposure against promoted `fact_positions` exposure and logs quarantined variance. |

Exit code is `1` if any `CRITICAL` check fails, and `0` otherwise.

---

## Analytical Risk Views (`sql/05_views.sql`)

- **`v_exposure_by_product_day`**: Daily total exposure, notional, market value, position count, and average exposure per product.
- **`v_dod_change`**: Day-over-day change per product via `LAG()`, with absolute change, `%` change (null-safe on Day 1 and zero prior exposure), and `ALERT`/`OK` flag against `pipeline_config.dod_threshold_pct`.
- **`v_top_movers`**: Top 5 products ranked (`RANK()`) by absolute DoD exposure change on the latest reporting date.
- **`v_limit_utilization`**: Latest-date product exposure vs `risk_limits`, classified as `OK` (`<= 80%`), `WARNING` (`> 80%` to `100%`), or `BREACH` (`> 100%`).
- **`v_concentration`** & **`v_top_10_counterparties`**: Latest-date exposure share `%` across both `PRODUCT` and `COUNTERPARTY` dimensions using `SUM() OVER` and `RANK() OVER`, plus Top-10 counterparties with cumulative share.
- **`v_rolling_exposure`**: 5-day rolling average and rolling peak (`MAX`) exposure per product.
- **`v_exposure_by_assetclass_currency`**: Pivot-style matrix of latest-date exposure by asset class across settlement currencies (`USD`, `EUR`, `GBP`, `JPY`, `CHF`, `Other`).

---

## How to Run

```powershell
# Install dependencies
pip install -r requirements.txt

# Run full pipeline (~100,000 rows with deliberate DQ anomalies -> exit code 1)
python run_pipeline.py --db risk_data.db --export-dir reports --threshold 10.0

# Run with clean generated data (all DQ checks pass -> exit code 0)
python run_pipeline.py --db clean_risk.db --export-dir reports_clean --clean

# Run 1,000,000-row benchmark with stage timings & EXPLAIN QUERY PLAN
python run_pipeline.py --db benchmark_1m.db --export-dir reports_1m --rows 1000000 --benchmark

# Run pytest unit tests
python -m pytest -v
```

### CLI Flags (`run_pipeline.py`)

| Flag | Default | Description |
| --- | --- | --- |
| `--db` | `risk_data.db` | Target SQLite database file |
| `--as-of-date` | Today (`YYYY-MM-DD`) | Reference date stored in `pipeline_config` |
| `--threshold` | `10.0` | Percentage threshold for DoD move alerts |
| `--export-dir` | `reports` | Directory for CSV exports and `risk_report.xlsx` |
| `--rows` | `100000` | Approximate sample position rows to generate |
| `--clean` | `False` | Generate clean data without injected anomalies |
| `--skip-load` | `False` | Validate existing `stg_positions` without regenerating |
| `--benchmark` | `False` | Print stage timings and `EXPLAIN QUERY PLAN` output |

---

## Sample Console Output (100k Run)

```text
==============================================================================
RISK DATA VALIDATION AND REPORTING PIPELINE
==============================================================================
Staging Rows         : 100,010
Promoted Fact Rows   : 99,858
Latest Date Exposure : 373,931,897.22
------------------------------------------------------------------------------
DQ Summary           : PASS=2 | FAIL=8 (CRITICAL=6, WARNING=2) | OVERALL=FAIL
------------------------------------------------------------------------------
Check  Severity  Status   Failed Rows  Check Name
DQ01   CRITICAL  FAIL              30  Null Check on Critical Columns
DQ02   CRITICAL  FAIL             100  Duplicate Positions (position_id + as_of_date)
DQ03   CRITICAL  FAIL              40  Negative Monetary Values
DQ04   CRITICAL  FAIL              20  Orphan Dimension Keys
DQ05   WARNING   FAIL               2  Missing Business Days
DQ06   WARNING   PASS               0  Stale or Future Dates
DQ07   WARNING   FAIL              32  Exposure Outliers (>3 StdDev or >50% DoD Jump)
DQ08   CRITICAL  FAIL              12  Invalid Currency or Status Codes
DQ09   WARNING   PASS               0  Daily Completeness vs Trailing 5-Day Average
DQ10   CRITICAL  FAIL               1  Staging vs Fact Exposure Reconciliation
```

---

## 1M-Row Benchmark & Index Optimization

Running against **1,000,010 staging rows** (`999,858` promoted fact rows):

- **Before optimization**: `v_exposure_by_product_day` grouped by `(as_of_date, product_id, ...)` against an index starting with `product_id`, causing a 1M-row `USE TEMP B-TREE FOR GROUP BY`, while `v_top_movers` scanned all 60 days. Total report query stage took **32.214s** (`rpt_dod_change`: `8.968s`, `rpt_rolling_exposure`: `8.556s`, `rpt_top_movers`: `8.293s`).
- **After optimization**:
  1. Aggregated `fact_positions` by `(product_id, as_of_date)` inside a CTE in `v_exposure_by_product_day` so SQLite performs a **covering index scan** (`SCAN f USING COVERING INDEX idx_fact_pos_product_date`) with **zero temp B-tree for GROUP BY**.
  2. Scoped `v_top_movers` to the latest two reporting dates and used direct scalar `MAX(as_of_date)` index seeks in `v_limit_utilization`, `v_concentration`, and `v_exposure_by_assetclass_currency`.
  3. Added covering columns to `idx_stg_pos_id_date`, `idx_stg_pos_product`, and `idx_fact_pos_date_product`, plus SQLite WAL/memory pragmas.
- **Optimized 1M-row report timings** (total `7_query_reports`: **1.390s**, >23x faster):
  - `rpt_summary`: `0.302s`
  - `rpt_dq_results`: `0.000s`
  - `rpt_exposure_by_product`: `0.539s`
  - `rpt_dod_change`: `0.618s`
  - `rpt_top_movers`: `0.025s`
  - `rpt_limit_utilization`: `0.178s`
  - `rpt_concentration`: `0.063s`
  - `rpt_top_10_counterparties`: `0.036s`
  - `rpt_rolling_exposure`: `0.519s`
  - `rpt_assetclass_currency`: `0.462s`

---

## Design Decisions

1. **Staging-then-Promote Pattern**: Loading into an unconstrained `stg_positions` table ensures upstream feed defects (nulls, duplicates, orphan keys, negative values) never abort ingestion silently or partially. Instead, SQL DQ checks capture full audit evidence before clean rows are promoted to `fact_positions`, and `DQ10` reconciles the exact quarantined exposure variance.
2. **Parameter-Free SQL Views via `pipeline_config`**: SQLite views disallow bind parameters (`:threshold`). Storing `as_of_date`, `lookback_days`, and `dod_threshold_pct` in a single-row `pipeline_config` table keeps all views dynamically configurable from the CLI while remaining queryable from any SQL client.
3. **ANSI SQL & PostgreSQL Portability**: Queries use standard CTEs and SQL:2003 window functions (`LAG`, `RANK`, `ROW_NUMBER`, `SUM/AVG/MAX OVER`), with inline comments noting PostgreSQL equivalents (`STDDEV_POP`, `GENERATE_SERIES`, `EXTRACT(DOW ...)`, `COPY`).

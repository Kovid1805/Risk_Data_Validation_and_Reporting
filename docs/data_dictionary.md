# Data Dictionary

## Core Tables (`sql/01_schema.sql`)

### `pipeline_config`
| Column | Type | Description |
| --- | --- | --- |
| `config_id` | `INTEGER PK` | Singleton row key (`1`). |
| `as_of_date` | `TEXT` | Reference valuation cutoff date (`YYYY-MM-DD`). |
| `lookback_days` | `INTEGER` | Expected historical lookback window (days). |
| `dod_threshold_pct` | `REAL` | Global day-over-day alert threshold (`%`). |
| `base_currency` | `TEXT` | Reporting currency (default `USD`). |
| `config_version` | `INTEGER` | Monotonic version bumped on every rule/override change. |

### `load_runs`
| Column | Type | Description |
| --- | --- | --- |
| `load_id` | `TEXT PK` | Unique ingestion batch identifier (`LOAD-...` or `DEMO-...`). |
| `file_name` | `TEXT` | Source filename ingested. |
| `dataset_type` | `TEXT` | `positions`, `products`, `counterparties`, `risk_limits`, `fx_rates`, or `demo`. |
| `sha256` | `TEXT` | SHA-256 digest of file contents for idempotency. |
| `row_count` | `INTEGER` | Number of parsed rows in the batch. |
| `as_of_date_scope` | `TEXT` | Date range covered by the batch. |
| `loaded_by` | `TEXT` | Username or service (`inbox_watcher`, `ui_upload`). |
| `loaded_at` | `TEXT` | UTC ISO-8601 ingestion timestamp. |

### `stg_positions` (Unconstrained Staging)
Raw landing table holding `position_id`, `as_of_date`, `product_id`, `counterparty_id`, `notional`, `market_value`, `exposure`, `currency`, `status`, `load_id`, `source_row_number`. Intentionally unconstrained so malformed feeds load and can be audited.

### `fact_positions` (Validated Analytical Fact)
Promoted clean records with `PRIMARY KEY (position_id, as_of_date)`, FKs to `dim_product` and `dim_counterparty`, non-negative `CHECK` constraints, `exposure_base` (converted via `fx_rates` to `base_currency`), `load_id`, and `source_row_number`.

### `quarantine_positions`
Every staging row rejected during promotion, tagged with `reason_code`:
`NULL_CRITICAL_FIELD`, `INVALID_DATE_FORMAT`, `STALE_OR_FUTURE_DATE`, `NEGATIVE_AMOUNT`, `INVALID_CURRENCY_OR_STATUS`, `ORPHAN_DIMENSION_KEY`, `MISSING_FX_RATE`, `CONFLICTING_DUPLICATE`, `EXACT_DUPLICATE`.

### `fx_rates`
Daily spot rates `(as_of_date, from_currency, to_currency, rate)` used to compute `exposure_base`.

### `risk_limits` & `counterparty_limits`
Effective-dated exposure limits (`limit_amount`, `effective_from`, `effective_to`) in `base_currency`.

### `dq_rules`, `product_dod_thresholds`, `dq_check_results`
Configurable DQ rule metadata (`enabled`, `severity`, `threshold_value`, `parameters_json`), per-product DoD overrides, and per-run `PASS`/`FAIL` audit evidence stamped with `config_version`.

### `exceptions` & `exception_history`
Workflow state (`OPEN`, `ACKNOWLEDGED`, `RESOLVED`, `WAIVED`) and immutable audit trail of every status/owner/waiver change.

### `report_publications`
Publish gate state (`DRAFT`, `PUBLISHED`, `PUBLISHED_WITH_WAIVERS`) per `run_id` with `approved_by`, `approval_reason`, and `published_at`.

### `users` & `pipeline_jobs`
RBAC accounts (`Viewer`, `Analyst`, `Admin` with bcrypt password hashes) and locked background job execution status (`QUEUED`, `RUNNING`, `SUCCEEDED`, `FAILED`).

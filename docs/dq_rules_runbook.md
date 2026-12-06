# DQ Rules Catalog & Remediation Runbook

## Rules Catalog (`sql/03_dq_checks.sql`)

| Rule ID | Default Severity | Stage | Threshold / Parameter | Quarantine Reason Code |
| --- | --- | --- | --- | --- |
| `DQ01` | `CRITICAL` | Pre-promote | Required non-null columns | `NULL_CRITICAL_FIELD` |
| `DQ02` | `CRITICAL` | Pre-promote | `(position_id, as_of_date)` uniqueness | `EXACT_DUPLICATE` / `CONFLICTING_DUPLICATE` |
| `DQ03` | `CRITICAL` | Pre-promote | `>= 0.0` | `NEGATIVE_AMOUNT` |
| `DQ04` | `CRITICAL` | Pre-promote | FK existence in dimensions | `ORPHAN_DIMENSION_KEY` |
| `DQ05` | `WARNING` | Pre-promote | Weekday calendar continuity | N/A (feed-level) |
| `DQ06` | `WARNING` | Pre-promote | `lookback_days = 120` | `STALE_OR_FUTURE_DATE` |
| `DQ07` | `WARNING` | Pre-promote | `sigma = 3.0` or `DoD > 50%` | Promoted (flagged for review) |
| `DQ08` | `CRITICAL` | Pre-promote | Allowed ISO CCY & status enum | `INVALID_CURRENCY_OR_STATUS` |
| `DQ09` | `WARNING` | Pre-promote | `max_drop_pct = 20.0` vs 5D avg | N/A (date-level) |
| `DQ10` | `CRITICAL` | Post-promote | `unexplained <= 0.01` | Pipeline integrity check |
| `DQ11` | `CRITICAL` | Pre-promote | FX rate present to `base_currency` | `MISSING_FX_RATE` |

---

## Operational Runbook: What to Do When a Check Fails

### `DQ01` — Null Check on Critical Columns (`CRITICAL`)
1. Open the **DQ01** inspector drawer to inspect `load_id`, `source_row_number`, and `missing_columns`.
2. Contact the upstream position-feed owner with the exact `file_name` and `source_row_number` rows.
3. Defective rows are automatically quarantined under `NULL_CRITICAL_FIELD`; once upstream re-delivers the corrected file for that `as_of_date`, upload it to idempotently replace the date.

### `DQ02` — Duplicate Positions (`CRITICAL`)
1. Check `duplicate_type` in the drill-down:
   - **`EXACT_DUPLICATE`**: Identical copies; earliest `source_row_number` was promoted and extra copies were quarantined cleanly (`EXACT_DUPLICATE`). Acknowledge and request upstream deduplication.
   - **`CONFLICTING_DUPLICATE`**: Same `(position_id, as_of_date)` with different exposure/product/counterparty. **All copies are quarantined** so risk is never guessed silently. Escalate to desk/middle-office to confirm the authoritative exposure and reload.

### `DQ03` — Negative Monetary Values (`CRITICAL`)
1. Inspect `violation_reason` (`notional<0`, `market_value<0`, `exposure<0`).
2. Confirm whether the feed erroneously sent signed P&L/short direction instead of unsigned gross EAD/notional. Correct upstream or adjust sign convention before re-uploading.

### `DQ04` — Orphan Dimension Keys (`CRITICAL`)
1. Inspect `orphan_type` (`ORPHAN_PRODUCT` or `ORPHAN_COUNTERPARTY`) to list missing IDs.
2. Upload updated `products` or `counterparties` CSV/XLSX with the new master-data records, then re-run SQL validation.

### `DQ05` — Missing Business Days (`WARNING`)
1. Inspect the missing weekday dates.
2. Verify whether the date was a market holiday; if it was an active trading day with a missed EOD delivery, obtain and upload the missing file.

### `DQ06` — Stale or Future Dates (`WARNING`)
1. Inspect `date_issue` (`FUTURE_DATE` or `STALE_DATE`).
2. Check if the source file contains misdated trade valuations or if `pipeline_config.as_of_date` / `DQ06` `lookback_days` needs updating. Stale/future rows are quarantined automatically.

### `DQ07` — Exposure Outliers (`WARNING`)
1. Inspect `outlier_reason` (`GT_3_STDDEV` or `POS_DOD_JUMP_GT_50PCT`).
2. Verify with Market Risk / Pricing whether the spike reflects a real block trade/market move or a fat-finger valuation error. If legitimate, **Waive** the exception with comment and expiry.

### `DQ08` — Invalid Currency or Status Codes (`CRITICAL`)
1. Inspect `domain_violation`.
2. Map non-standard currencies (e.g. `US` -> `USD`) or invalid lifecycle statuses upstream and reload.

### `DQ09` — Daily Completeness Drop >20% (`WARNING`)
1. Inspect the flagged date and `pct_change_vs_avg`.
2. Confirm with upstream operations whether the batch was truncated/partial or reflects a genuine book wind-down/holiday half-day.

### `DQ10` — Reconciliation Bridge Variance (`CRITICAL`)
1. Open **Reconciliation Bridge** (`v_reconciliation_bridge`) and verify `UNEXPLAINED_VARIANCE`.
2. Any non-zero `unexplained_exposure` indicates manual tampering or mid-run failure in `fact_positions` or `quarantine_positions`. Re-run promotion cleanly from `stg_positions` and escalate to engineering if it persists.

### `DQ11` — Missing FX Rate (`CRITICAL`)
1. Inspect `from_currency`, `to_currency`, and `as_of_date`.
2. Upload the missing spot rates via `fx_rates` CSV/XLSX and re-run validation to promote quarantined positions into `fact_positions`.

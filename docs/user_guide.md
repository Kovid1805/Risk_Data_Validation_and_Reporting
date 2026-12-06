# User Guide — Risk Data Validation & Reporting

## 1. Roles & Authentication
The application enforces JWT + bcrypt role-based access control:
- **Viewer**: Read-only access to Executive Pulse, QA Gate & Audit, Product & DoD Matrix, Limits & Counterparties, DQ drill-downs, Date Comparison, and report downloads.
- **Analyst**: All Viewer privileges plus CSV/XLSX upload, `inbox/` folder scanning, pipeline execution, exception actions (`Acknowledge`, `Resolve`, `Waive`), and publishing clean runs (`CRITICAL = 0`).
- **Admin**: All Analyst privileges plus publishing with `CRITICAL` failures (`PUBLISHED_WITH_WAIVERS`, requiring an approval reason) and editing `dq_rules`, per-product DoD thresholds, and effective-dated risk limits.

Default local dev accounts (override via `.env`):
- `admin` / `$ADMIN_PASSWORD` (role: `Admin`)
- `analyst` / `$ANALYST_PASSWORD` (role: `Analyst`)
- `viewer` / `$VIEWER_PASSWORD` (role: `Viewer`)

---

## 2. Loading Real Data
1. Download CSV templates from the **Upload CSV / XLSX** modal (or `templates/`).
2. Load reference data first (`products`, `counterparties`, `risk_limits`, `fx_rates`), then `positions`.
3. Column aliases in `mapping.yaml` are applied automatically; missing required columns are rejected immediately with an explicit error listing missing fields.
4. **Watched `inbox/` Folder**: Drop files prefixed with `products_`, `counterparties_`, `risk_limits_`, `fx_rates_`, or `positions_` into `inbox/` and click **Scan inbox/ & Validate** (or let `scheduler.py` ingest automatically).
5. Loads are **idempotent per `as_of_date`** and tracked by SHA-256 hash in `load_runs`, tagging every staging/fact row with `load_id` and `source_row_number`.

---

## 3. Reviewing Failures & Publishing
- **QA Gate & Audit**: Inspect `DQ01`–`DQ11` results, the 30-day pass-rate history, and the **Reconciliation Bridge** (`Staging = Promoted + Quarantined by Reason`, `Unexplained = 0.00`).
- **Drill-Down & Exception Workflow**: Click any DQ tile or row to inspect paginated offending rows in the right-hand drawer, view the SQL rule, and **Acknowledge**, **Resolve**, or **Waive** with owner, comment, reason, and expiry date.
- **Publish Gate**: Every run starts in `DRAFT`. Click **Publish** in the telemetry bar:
  - `0 CRITICAL` failures → publishes as `PUBLISHED`.
  - `>=1 CRITICAL` failures → blocked unless an **Admin** approves with a mandatory written reason (`PUBLISHED_WITH_WAIVERS`). Both the dashboard and Excel `Summary` sheet record the publication state.

---

## 4. Synthetic Demo Mode
To generate synthetic multi-asset sample data (including deterministic injected anomalies), start the app with `DEMO_MODE=true`. A visible **"Synthetic demo data"** banner is displayed whenever demo mode or synthetic data is active.

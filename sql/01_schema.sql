-- =============================================================================
-- File: 01_schema.sql
-- Purpose: Core DDL for Risk Data Validation and Reporting pipeline (SQLite 3.25+)
-- =============================================================================

PRAGMA foreign_keys = ON;

-- -----------------------------------------------------------------------------
-- Runtime pipeline configuration (single-row parameter & config_version table)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pipeline_config (
    config_id         INTEGER PRIMARY KEY CHECK (config_id = 1),
    as_of_date        TEXT    NOT NULL CHECK (as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    lookback_days     INTEGER NOT NULL DEFAULT 120 CHECK (lookback_days > 0),
    dod_threshold_pct REAL    NOT NULL DEFAULT 10.0 CHECK (dod_threshold_pct >= 0.0),
    base_currency     TEXT    NOT NULL DEFAULT 'USD' CHECK (LENGTH(base_currency) = 3 AND base_currency = UPPER(base_currency)),
    config_version    INTEGER NOT NULL DEFAULT 1 CHECK (config_version >= 1)
);

INSERT OR IGNORE INTO pipeline_config (
    config_id,
    as_of_date,
    lookback_days,
    dod_threshold_pct,
    base_currency,
    config_version
)
VALUES (
    1,
    DATE('now'),
    120,
    10.0,
    'USD',
    1
);

-- -----------------------------------------------------------------------------
-- Configurable DQ Rules Registry
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dq_rules (
    rule_id         TEXT    PRIMARY KEY,
    rule_name       TEXT    NOT NULL,
    severity        TEXT    NOT NULL CHECK (severity IN ('CRITICAL', 'WARNING')),
    enabled         INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    threshold_value REAL,
    parameters_json TEXT,
    config_version  INTEGER NOT NULL DEFAULT 1,
    updated_by      TEXT    NOT NULL DEFAULT 'system',
    updated_at      TEXT    NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

INSERT OR IGNORE INTO dq_rules (rule_id, rule_name, severity, enabled, threshold_value, parameters_json) VALUES
    ('DQ01', 'Null Check on Critical Columns', 'CRITICAL', 1, NULL, '{"columns":["position_id","as_of_date","product_id","counterparty_id","exposure"]}'),
    ('DQ02', 'Duplicate Positions (position_id + as_of_date)', 'CRITICAL', 1, NULL, '{"quarantine_conflicts":true}'),
    ('DQ03', 'Negative Monetary Values', 'CRITICAL', 1, 0.0, '{"min_value":0.0}'),
    ('DQ04', 'Orphan Dimension Keys', 'CRITICAL', 1, NULL, '{"dimensions":["dim_product","dim_counterparty"]}'),
    ('DQ05', 'Missing Business Days', 'WARNING', 1, NULL, '{"exclude_weekends":true}'),
    ('DQ06', 'Stale or Future Dates', 'WARNING', 1, 120.0, '{"lookback_days":120}'),
    ('DQ07', 'Exposure Outliers (>3 StdDev or >50% DoD Jump)', 'WARNING', 1, 3.0, '{"sigma":3.0,"dod_jump_pct":50.0}'),
    ('DQ08', 'Invalid Currency or Status Codes', 'CRITICAL', 1, NULL, '{}'),
    ('DQ09', 'Daily Completeness vs Trailing 5-Day Average', 'WARNING', 1, 20.0, '{"max_drop_pct":20.0,"window_days":5}'),
    ('DQ10', 'Staging vs Fact + Quarantine Reconciliation Bridge', 'CRITICAL', 1, 0.01, '{"tolerance":0.01}'),
    ('DQ11', 'Missing FX Rate for Position Currency', 'CRITICAL', 1, NULL, '{}');

-- -----------------------------------------------------------------------------
-- Audit Lineage: File & Batch Load Runs
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS load_runs (
    load_id          TEXT    PRIMARY KEY,
    file_name        TEXT    NOT NULL,
    dataset_type     TEXT    NOT NULL CHECK (dataset_type IN (
        'positions', 'products', 'counterparties', 'risk_limits', 'fx_rates', 'demo'
    )),
    sha256           TEXT    NOT NULL,
    row_count        INTEGER NOT NULL CHECK (row_count >= 0),
    as_of_date_scope TEXT,
    loaded_by        TEXT    NOT NULL DEFAULT 'system',
    loaded_at        TEXT    NOT NULL
);

-- -----------------------------------------------------------------------------
-- Dimension: Financial Products & Per-Product DoD Threshold Overrides
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_product (
    product_id   TEXT PRIMARY KEY,
    product_name TEXT NOT NULL CHECK (LENGTH(TRIM(product_name)) > 0),
    asset_class  TEXT NOT NULL CHECK (asset_class IN ('Equities', 'Fixed Income', 'FX', 'Commodities')),
    currency     TEXT NOT NULL CHECK (LENGTH(currency) = 3 AND currency = UPPER(currency))
);

CREATE TABLE IF NOT EXISTS product_dod_thresholds (
    product_id        TEXT PRIMARY KEY REFERENCES dim_product (product_id),
    dod_threshold_pct REAL NOT NULL CHECK (dod_threshold_pct >= 0.0),
    updated_by        TEXT NOT NULL DEFAULT 'system',
    updated_at        TEXT NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- -----------------------------------------------------------------------------
-- Dimension: Counterparties
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_counterparty (
    counterparty_id   TEXT PRIMARY KEY,
    counterparty_name TEXT NOT NULL CHECK (LENGTH(TRIM(counterparty_name)) > 0),
    rating            TEXT NOT NULL CHECK (rating IN (
        'AAA', 'AA+', 'AA', 'AA-',
        'A+', 'A', 'A-',
        'BBB+', 'BBB', 'BBB-',
        'BB+', 'BB', 'BB-',
        'B+', 'B', 'NR'
    )),
    country           TEXT NOT NULL CHECK (LENGTH(country) = 2 AND country = UPPER(country))
);

-- -----------------------------------------------------------------------------
-- Reference: Effective-Dated Product & Counterparty Risk Limits (base currency)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS risk_limits (
    limit_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id     TEXT NOT NULL REFERENCES dim_product (product_id),
    limit_amount   REAL NOT NULL CHECK (limit_amount > 0.0),
    effective_from TEXT NOT NULL DEFAULT '1900-01-01' CHECK (effective_from GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    effective_to   TEXT CHECK (effective_to IS NULL OR effective_to GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    UNIQUE (product_id, effective_from)
);

CREATE TABLE IF NOT EXISTS counterparty_limits (
    limit_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    counterparty_id TEXT NOT NULL REFERENCES dim_counterparty (counterparty_id),
    limit_amount    REAL NOT NULL CHECK (limit_amount > 0.0),
    effective_from  TEXT NOT NULL DEFAULT '1900-01-01' CHECK (effective_from GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    effective_to    TEXT CHECK (effective_to IS NULL OR effective_to GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    UNIQUE (counterparty_id, effective_from)
);

-- -----------------------------------------------------------------------------
-- Reference: Daily FX Spot Rates
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS fx_rates (
    as_of_date    TEXT NOT NULL CHECK (as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    from_currency TEXT NOT NULL CHECK (LENGTH(from_currency) = 3 AND from_currency = UPPER(from_currency)),
    to_currency   TEXT NOT NULL CHECK (LENGTH(to_currency) = 3 AND to_currency = UPPER(to_currency)),
    rate          REAL NOT NULL CHECK (rate > 0.0),
    PRIMARY KEY (as_of_date, from_currency, to_currency)
);

-- -----------------------------------------------------------------------------
-- Staging: Raw Risk Positions (NO CONSTRAINTS by design to allow dirty loads)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stg_positions (
    position_id       TEXT,
    as_of_date        TEXT,
    product_id        TEXT,
    counterparty_id   TEXT,
    notional          REAL,
    market_value      REAL,
    exposure          REAL,
    currency          TEXT,
    status            TEXT,
    load_id           TEXT,
    source_row_number INTEGER
);

-- -----------------------------------------------------------------------------
-- Quarantine: Rejected Staging Positions with Explicit Reason Code
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS quarantine_positions (
    quarantine_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id       TEXT,
    as_of_date        TEXT,
    product_id        TEXT,
    counterparty_id   TEXT,
    notional          REAL,
    market_value      REAL,
    exposure          REAL,
    exposure_base     REAL,
    currency          TEXT,
    status            TEXT,
    load_id           TEXT,
    source_row_number INTEGER,
    reason_code       TEXT    NOT NULL,
    quarantined_at    TEXT    NOT NULL DEFAULT (STRFTIME('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- -----------------------------------------------------------------------------
-- Fact: Validated Risk Positions (promoted from stg_positions)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS fact_positions (
    position_id       TEXT NOT NULL,
    as_of_date        TEXT NOT NULL CHECK (as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    product_id        TEXT NOT NULL REFERENCES dim_product (product_id),
    counterparty_id   TEXT NOT NULL REFERENCES dim_counterparty (counterparty_id),
    notional          REAL NOT NULL CHECK (notional >= 0.0),
    market_value      REAL NOT NULL CHECK (market_value >= 0.0),
    exposure          REAL NOT NULL CHECK (exposure >= 0.0),
    exposure_base     REAL NOT NULL CHECK (exposure_base >= 0.0),
    currency          TEXT NOT NULL CHECK (currency IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF', 'CAD', 'AUD', 'SGD', 'HKD')),
    status            TEXT NOT NULL CHECK (status IN ('ACTIVE', 'SETTLED', 'MATURED', 'CANCELLED')),
    load_id           TEXT,
    source_row_number INTEGER,
    PRIMARY KEY (position_id, as_of_date)
);

-- -----------------------------------------------------------------------------
-- Audit Log: Data Quality Check Results
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dq_check_results (
    run_id           TEXT    NOT NULL,
    run_timestamp    TEXT    NOT NULL,
    check_id         TEXT    NOT NULL,
    check_name       TEXT    NOT NULL,
    severity         TEXT    NOT NULL CHECK (severity IN ('CRITICAL', 'WARNING')),
    status           TEXT    NOT NULL CHECK (status IN ('PASS', 'FAIL')),
    failed_row_count INTEGER NOT NULL CHECK (failed_row_count >= 0),
    details          TEXT,
    config_version   INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (run_id, check_id)
);

-- -----------------------------------------------------------------------------
-- Exception Workflow & Immutable Change History
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS exceptions (
    exception_id  TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL,
    check_id      TEXT NOT NULL,
    as_of_date    TEXT,
    status        TEXT NOT NULL CHECK (status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED', 'WAIVED')),
    owner         TEXT,
    comment       TEXT,
    waiver_reason TEXT,
    waiver_expiry TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exception_history (
    history_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    exception_id    TEXT NOT NULL REFERENCES exceptions (exception_id),
    previous_status TEXT,
    new_status      TEXT NOT NULL CHECK (new_status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED', 'WAIVED')),
    changed_by      TEXT NOT NULL,
    comment         TEXT,
    waiver_reason   TEXT,
    waiver_expiry   TEXT,
    changed_at      TEXT NOT NULL
);

-- -----------------------------------------------------------------------------
-- Publish Gate: Report Publication State (DRAFT / PUBLISHED / PUBLISHED_WITH_WAIVERS)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS report_publications (
    publication_id        TEXT PRIMARY KEY,
    run_id                TEXT NOT NULL,
    as_of_date            TEXT,
    publish_status        TEXT NOT NULL CHECK (publish_status IN ('DRAFT', 'PUBLISHED', 'PUBLISHED_WITH_WAIVERS')),
    critical_fail_count   INTEGER NOT NULL DEFAULT 0,
    waived_critical_count INTEGER NOT NULL DEFAULT 0,
    approved_by           TEXT,
    approval_reason       TEXT,
    config_version        INTEGER NOT NULL DEFAULT 1,
    published_at          TEXT
);

-- -----------------------------------------------------------------------------
-- Phase 3: Schema Migrations, RBAC Users, and Background Pipeline Jobs
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    user_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('Viewer', 'Analyst', 'Admin')),
    active        INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pipeline_jobs (
    job_id        TEXT PRIMARY KEY,
    status        TEXT NOT NULL CHECK (status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')),
    exit_code     INTEGER,
    triggered_by  TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    error_message TEXT
);

-- -----------------------------------------------------------------------------
-- Indexes for DQ checks, quarantine, limits, and analytical reporting views
-- -----------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_stg_pos_id_date
    ON stg_positions (position_id, as_of_date, product_id, exposure);

CREATE INDEX IF NOT EXISTS idx_stg_pos_date
    ON stg_positions (as_of_date);

CREATE INDEX IF NOT EXISTS idx_stg_pos_product
    ON stg_positions (product_id, as_of_date, exposure);

CREATE INDEX IF NOT EXISTS idx_stg_pos_counterparty
    ON stg_positions (counterparty_id);

CREATE INDEX IF NOT EXISTS idx_stg_pos_load_id
    ON stg_positions (load_id);

CREATE INDEX IF NOT EXISTS idx_quarantine_reason
    ON quarantine_positions (reason_code, as_of_date);

CREATE INDEX IF NOT EXISTS idx_fact_pos_date_product
    ON fact_positions (as_of_date, product_id, exposure_base, exposure, notional, market_value);

CREATE INDEX IF NOT EXISTS idx_fact_pos_product_date
    ON fact_positions (product_id, as_of_date, exposure_base, exposure, notional, market_value);

CREATE INDEX IF NOT EXISTS idx_fact_pos_date_cpty
    ON fact_positions (as_of_date, counterparty_id, exposure_base);

CREATE INDEX IF NOT EXISTS idx_dq_results_run_ts
    ON dq_check_results (run_timestamp, run_id);

CREATE INDEX IF NOT EXISTS idx_load_runs_sha
    ON load_runs (dataset_type, sha256);

CREATE INDEX IF NOT EXISTS idx_exceptions_check_status
    ON exceptions (check_id, status);

CREATE INDEX IF NOT EXISTS idx_risk_limits_prod_eff
    ON risk_limits (product_id, effective_from);

CREATE INDEX IF NOT EXISTS idx_cpty_limits_eff
    ON counterparty_limits (counterparty_id, effective_from);

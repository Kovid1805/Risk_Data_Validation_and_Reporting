-- =============================================================================
-- File: 01_schema.sql
-- Purpose: Core DDL for Risk Data Validation and Reporting pipeline (SQLite 3.25+)
-- Notes:
--   - Enables foreign key enforcement per SQLite connection.
--   - stg_positions intentionally has NO constraints so dirty source records load.
--   - fact_positions enforces PK, FK, NOT NULL, and domain CHECK constraints.
--   - pipeline_config stores runtime parameters so SQL views stay parameter-free.
-- =============================================================================

PRAGMA foreign_keys = ON;

-- -----------------------------------------------------------------------------
-- Runtime pipeline configuration (single-row parameter table)
-- PostgreSQL note: Could alternatively use session GUC settings (SET app.xxx).
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS pipeline_config (
    config_id         INTEGER PRIMARY KEY CHECK (config_id = 1),
    as_of_date        TEXT    NOT NULL CHECK (as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    lookback_days     INTEGER NOT NULL DEFAULT 120 CHECK (lookback_days > 0),
    dod_threshold_pct REAL    NOT NULL DEFAULT 10.0 CHECK (dod_threshold_pct >= 0.0)
);

INSERT OR IGNORE INTO pipeline_config (
    config_id,
    as_of_date,
    lookback_days,
    dod_threshold_pct
)
VALUES (
    1,
    DATE('now'),
    120,
    10.0
);

-- -----------------------------------------------------------------------------
-- Dimension: Financial Products
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_product (
    product_id   TEXT PRIMARY KEY,
    product_name TEXT NOT NULL CHECK (LENGTH(TRIM(product_name)) > 0),
    asset_class  TEXT NOT NULL CHECK (asset_class IN ('Equities', 'Fixed Income', 'FX', 'Commodities')),
    currency     TEXT NOT NULL CHECK (LENGTH(currency) = 3 AND currency = UPPER(currency))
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
-- Reference: Product Risk Limits
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS risk_limits (
    product_id   TEXT PRIMARY KEY REFERENCES dim_product (product_id),
    limit_amount REAL NOT NULL CHECK (limit_amount > 0.0)
);

-- -----------------------------------------------------------------------------
-- Staging: Raw Risk Positions (NO CONSTRAINTS by design to allow dirty loads)
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stg_positions (
    position_id     TEXT,
    as_of_date      TEXT,
    product_id      TEXT,
    counterparty_id TEXT,
    notional        REAL,
    market_value    REAL,
    exposure        REAL,
    currency        TEXT,
    status          TEXT
);

-- -----------------------------------------------------------------------------
-- Fact: Validated Risk Positions (promoted from stg_positions)
-- PostgreSQL note: Use NUMERIC(18, 4) for monetary columns and DATE for as_of_date.
-- -----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS fact_positions (
    position_id     TEXT NOT NULL,
    as_of_date      TEXT NOT NULL CHECK (as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    product_id      TEXT NOT NULL REFERENCES dim_product (product_id),
    counterparty_id TEXT NOT NULL REFERENCES dim_counterparty (counterparty_id),
    notional        REAL NOT NULL CHECK (notional >= 0.0),
    market_value    REAL NOT NULL CHECK (market_value >= 0.0),
    exposure        REAL NOT NULL CHECK (exposure >= 0.0),
    currency        TEXT NOT NULL CHECK (currency IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF', 'CAD', 'AUD', 'SGD', 'HKD')),
    status          TEXT NOT NULL CHECK (status IN ('ACTIVE', 'SETTLED', 'MATURED', 'CANCELLED')),
    PRIMARY KEY (position_id, as_of_date)
);

-- -----------------------------------------------------------------------------
-- Audit Log: Data Quality Check Results
-- PostgreSQL note: Use TIMESTAMPTZ for run_timestamp and JSONB/TEXT for details.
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
    PRIMARY KEY (run_id, check_id)
);

-- -----------------------------------------------------------------------------
-- Indexes for DQ checks and analytical reporting views
-- -----------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_stg_pos_id_date
    ON stg_positions (position_id, as_of_date, product_id, exposure);

CREATE INDEX IF NOT EXISTS idx_stg_pos_date
    ON stg_positions (as_of_date);

CREATE INDEX IF NOT EXISTS idx_stg_pos_product
    ON stg_positions (product_id, as_of_date, exposure);

CREATE INDEX IF NOT EXISTS idx_stg_pos_counterparty
    ON stg_positions (counterparty_id);

CREATE INDEX IF NOT EXISTS idx_fact_pos_date_product
    ON fact_positions (as_of_date, product_id, exposure, notional, market_value);

CREATE INDEX IF NOT EXISTS idx_fact_pos_product_date
    ON fact_positions (product_id, as_of_date, exposure, notional, market_value);

CREATE INDEX IF NOT EXISTS idx_fact_pos_date_cpty
    ON fact_positions (as_of_date, counterparty_id, exposure);

CREATE INDEX IF NOT EXISTS idx_dq_results_run_ts
    ON dq_check_results (run_timestamp, run_id);

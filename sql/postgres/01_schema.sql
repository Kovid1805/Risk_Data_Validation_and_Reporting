-- =============================================================================
-- File: sql/postgres/01_schema.sql
-- Purpose: PostgreSQL 15+ DDL dialect for Risk Data Validation and Reporting
-- =============================================================================

CREATE TABLE IF NOT EXISTS pipeline_config (
    config_id         INTEGER PRIMARY KEY CHECK (config_id = 1),
    as_of_date        DATE         NOT NULL DEFAULT CURRENT_DATE,
    lookback_days     INTEGER      NOT NULL DEFAULT 120 CHECK (lookback_days > 0),
    dod_threshold_pct NUMERIC(8,2) NOT NULL DEFAULT 10.0 CHECK (dod_threshold_pct >= 0.0),
    base_currency     CHAR(3)      NOT NULL DEFAULT 'USD' CHECK (base_currency = UPPER(base_currency)),
    config_version    INTEGER      NOT NULL DEFAULT 1
);

INSERT INTO pipeline_config (config_id, as_of_date, lookback_days, dod_threshold_pct, base_currency, config_version)
VALUES (1, CURRENT_DATE, 120, 10.0, 'USD', 1)
ON CONFLICT (config_id) DO NOTHING;

CREATE TABLE IF NOT EXISTS dq_rules (
    rule_id         TEXT PRIMARY KEY,
    rule_name       TEXT NOT NULL,
    severity        TEXT NOT NULL CHECK (severity IN ('CRITICAL', 'WARNING')),
    enabled         BOOLEAN NOT NULL DEFAULT TRUE,
    threshold_value NUMERIC(12,4),
    parameters_json JSONB,
    config_version  INTEGER NOT NULL DEFAULT 1,
    updated_by      TEXT NOT NULL DEFAULT 'system',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS load_runs (
    load_id          TEXT PRIMARY KEY,
    file_name        TEXT NOT NULL,
    dataset_type     TEXT NOT NULL,
    sha256           TEXT NOT NULL,
    row_count        INTEGER NOT NULL CHECK (row_count >= 0),
    as_of_date_scope TEXT,
    loaded_by        TEXT NOT NULL DEFAULT 'system',
    loaded_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS dim_product (
    product_id   TEXT PRIMARY KEY,
    product_name TEXT NOT NULL,
    asset_class  TEXT NOT NULL CHECK (asset_class IN ('Equities', 'Fixed Income', 'FX', 'Commodities')),
    currency     CHAR(3) NOT NULL CHECK (currency = UPPER(currency))
);

CREATE TABLE IF NOT EXISTS product_dod_thresholds (
    product_id        TEXT PRIMARY KEY REFERENCES dim_product (product_id),
    dod_threshold_pct NUMERIC(8,2) NOT NULL CHECK (dod_threshold_pct >= 0.0),
    updated_by        TEXT NOT NULL DEFAULT 'system',
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS dim_counterparty (
    counterparty_id   TEXT PRIMARY KEY,
    counterparty_name TEXT NOT NULL,
    rating            TEXT NOT NULL,
    country           CHAR(2) NOT NULL CHECK (country = UPPER(country))
);

CREATE TABLE IF NOT EXISTS risk_limits (
    limit_id       BIGSERIAL PRIMARY KEY,
    product_id     TEXT NOT NULL REFERENCES dim_product (product_id),
    limit_amount   NUMERIC(18,4) NOT NULL CHECK (limit_amount > 0),
    effective_from DATE NOT NULL DEFAULT DATE '1900-01-01',
    effective_to   DATE,
    UNIQUE (product_id, effective_from)
);

CREATE TABLE IF NOT EXISTS counterparty_limits (
    limit_id        BIGSERIAL PRIMARY KEY,
    counterparty_id TEXT NOT NULL REFERENCES dim_counterparty (counterparty_id),
    limit_amount    NUMERIC(18,4) NOT NULL CHECK (limit_amount > 0),
    effective_from  DATE NOT NULL DEFAULT DATE '1900-01-01',
    effective_to    DATE,
    UNIQUE (counterparty_id, effective_from)
);

CREATE TABLE IF NOT EXISTS fx_rates (
    as_of_date    DATE NOT NULL,
    from_currency CHAR(3) NOT NULL,
    to_currency   CHAR(3) NOT NULL,
    rate          NUMERIC(18,8) NOT NULL CHECK (rate > 0),
    PRIMARY KEY (as_of_date, from_currency, to_currency)
);

CREATE TABLE IF NOT EXISTS stg_positions (
    staging_id        BIGSERIAL PRIMARY KEY,
    position_id       TEXT,
    as_of_date        TEXT,
    product_id        TEXT,
    counterparty_id   TEXT,
    notional          NUMERIC(18,4),
    market_value      NUMERIC(18,4),
    exposure          NUMERIC(18,4),
    currency          TEXT,
    status            TEXT,
    load_id           TEXT,
    source_row_number INTEGER
);

CREATE TABLE IF NOT EXISTS quarantine_positions (
    quarantine_id     BIGSERIAL PRIMARY KEY,
    position_id       TEXT,
    as_of_date        TEXT,
    product_id        TEXT,
    counterparty_id   TEXT,
    notional          NUMERIC(18,4),
    market_value      NUMERIC(18,4),
    exposure          NUMERIC(18,4),
    exposure_base     NUMERIC(18,4),
    currency          TEXT,
    status            TEXT,
    load_id           TEXT,
    source_row_number INTEGER,
    reason_code       TEXT NOT NULL,
    quarantined_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS fact_positions (
    position_id       TEXT NOT NULL,
    as_of_date        DATE NOT NULL,
    product_id        TEXT NOT NULL REFERENCES dim_product (product_id),
    counterparty_id   TEXT NOT NULL REFERENCES dim_counterparty (counterparty_id),
    notional          NUMERIC(18,4) NOT NULL CHECK (notional >= 0),
    market_value      NUMERIC(18,4) NOT NULL CHECK (market_value >= 0),
    exposure          NUMERIC(18,4) NOT NULL CHECK (exposure >= 0),
    exposure_base     NUMERIC(18,4) NOT NULL CHECK (exposure_base >= 0),
    currency          CHAR(3) NOT NULL,
    status            TEXT NOT NULL CHECK (status IN ('ACTIVE', 'SETTLED', 'MATURED', 'CANCELLED')),
    load_id           TEXT,
    source_row_number INTEGER,
    PRIMARY KEY (position_id, as_of_date)
);

CREATE TABLE IF NOT EXISTS dq_check_results (
    run_id           TEXT NOT NULL,
    run_timestamp    TIMESTAMPTZ NOT NULL,
    check_id         TEXT NOT NULL,
    check_name       TEXT NOT NULL,
    severity         TEXT NOT NULL CHECK (severity IN ('CRITICAL', 'WARNING')),
    status           TEXT NOT NULL CHECK (status IN ('PASS', 'FAIL')),
    failed_row_count INTEGER NOT NULL CHECK (failed_row_count >= 0),
    details          TEXT,
    config_version   INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (run_id, check_id)
);

CREATE TABLE IF NOT EXISTS exceptions (
    exception_id  TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL,
    check_id      TEXT NOT NULL,
    as_of_date    DATE,
    status        TEXT NOT NULL CHECK (status IN ('OPEN', 'ACKNOWLEDGED', 'RESOLVED', 'WAIVED')),
    owner         TEXT,
    comment       TEXT,
    waiver_reason TEXT,
    waiver_expiry DATE,
    created_at    TIMESTAMPTZ NOT NULL,
    updated_at    TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS exception_history (
    history_id      BIGSERIAL PRIMARY KEY,
    exception_id    TEXT NOT NULL REFERENCES exceptions (exception_id),
    previous_status TEXT,
    new_status      TEXT NOT NULL,
    changed_by      TEXT NOT NULL,
    comment         TEXT,
    waiver_reason   TEXT,
    waiver_expiry   DATE,
    changed_at      TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS report_publications (
    publication_id        TEXT PRIMARY KEY,
    run_id                TEXT NOT NULL,
    as_of_date            DATE,
    publish_status        TEXT NOT NULL CHECK (publish_status IN ('DRAFT', 'PUBLISHED', 'PUBLISHED_WITH_WAIVERS')),
    critical_fail_count   INTEGER NOT NULL DEFAULT 0,
    waived_critical_count INTEGER NOT NULL DEFAULT 0,
    approved_by           TEXT,
    approval_reason       TEXT,
    config_version        INTEGER NOT NULL DEFAULT 1,
    published_at          TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    description TEXT NOT NULL,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS users (
    user_id       BIGSERIAL PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('Viewer', 'Analyst', 'Admin')),
    active        BOOLEAN NOT NULL DEFAULT TRUE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS pipeline_jobs (
    job_id        TEXT PRIMARY KEY,
    status        TEXT NOT NULL CHECK (status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED')),
    exit_code     INTEGER,
    triggered_by  TEXT NOT NULL,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at   TIMESTAMPTZ,
    error_message TEXT
);

CREATE INDEX IF NOT EXISTS idx_pg_fact_date_prod ON fact_positions (as_of_date, product_id) INCLUDE (exposure_base, exposure, notional, market_value);
CREATE INDEX IF NOT EXISTS idx_pg_fact_prod_date ON fact_positions (product_id, as_of_date) INCLUDE (exposure_base, exposure, notional, market_value);
CREATE INDEX IF NOT EXISTS idx_pg_fact_date_cpty ON fact_positions (as_of_date, counterparty_id) INCLUDE (exposure_base);

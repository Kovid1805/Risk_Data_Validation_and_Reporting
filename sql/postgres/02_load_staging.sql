-- =============================================================================
-- File: sql/postgres/02_load_staging.sql
-- Purpose: PostgreSQL dialect clean-row promotion and quarantine routing
-- =============================================================================

TRUNCATE TABLE fact_positions;
TRUNCATE TABLE quarantine_positions;

WITH cfg AS (
    SELECT as_of_date AS ref_date, lookback_days, base_currency
    FROM pipeline_config
    WHERE config_id = 1
),
row_validated AS (
    SELECT
        s.staging_id,
        s.position_id,
        s.as_of_date,
        s.product_id,
        s.counterparty_id,
        s.notional,
        s.market_value,
        s.exposure,
        s.currency,
        s.status,
        s.load_id,
        s.source_row_number,
        CASE
            WHEN s.exposure IS NOT NULL
             AND (s.currency = cfg.base_currency OR fx.rate IS NOT NULL)
            THEN ROUND(s.exposure * COALESCE(fx.rate, 1.0), 2)
            ELSE NULL
        END AS exposure_base,
        CASE
            WHEN NULLIF(TRIM(s.position_id), '') IS NULL
              OR NULLIF(TRIM(s.as_of_date), '') IS NULL
              OR NULLIF(TRIM(s.product_id), '') IS NULL
              OR NULLIF(TRIM(s.counterparty_id), '') IS NULL
              OR s.notional IS NULL OR s.market_value IS NULL OR s.exposure IS NULL
                THEN 'NULL_CRITICAL_FIELD'
            WHEN s.as_of_date !~ '^\d{4}-\d{2}-\d{2}$'
                THEN 'INVALID_DATE_FORMAT'
            WHEN s.as_of_date::DATE > cfg.ref_date
              OR s.as_of_date::DATE < cfg.ref_date - (cfg.lookback_days || ' days')::INTERVAL
                THEN 'STALE_OR_FUTURE_DATE'
            WHEN s.notional < 0 OR s.market_value < 0 OR s.exposure < 0
                THEN 'NEGATIVE_AMOUNT'
            WHEN s.currency NOT IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF', 'CAD', 'AUD', 'SGD', 'HKD')
              OR s.status NOT IN ('ACTIVE', 'SETTLED', 'MATURED', 'CANCELLED')
                THEN 'INVALID_CURRENCY_OR_STATUS'
            WHEN NOT EXISTS (SELECT 1 FROM dim_product p WHERE p.product_id = s.product_id)
              OR NOT EXISTS (SELECT 1 FROM dim_counterparty c WHERE c.counterparty_id = s.counterparty_id)
                THEN 'ORPHAN_DIMENSION_KEY'
            WHEN s.currency <> cfg.base_currency AND fx.rate IS NULL
                THEN 'MISSING_FX_RATE'
            ELSE NULL
        END AS pre_dup_reason
    FROM stg_positions AS s
    CROSS JOIN cfg
    LEFT JOIN fx_rates AS fx
        ON s.as_of_date ~ '^\d{4}-\d{2}-\d{2}$'
       AND fx.as_of_date = s.as_of_date::DATE
       AND fx.from_currency = s.currency
       AND fx.to_currency = cfg.base_currency
)
SELECT COUNT(*) AS validated_staging_rows FROM row_validated;

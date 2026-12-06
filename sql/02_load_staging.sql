-- =============================================================================
-- File: 02_load_staging.sql
-- Purpose: Staging preparation, FX conversion, deterministic deduplication,
--          quarantine routing, and clean-row promotion to fact_positions.
-- Notes:
--   - Named statements are tagged with `-- @name: <statement_name>`.
--   - Every staging row is routed either to fact_positions OR to
--     quarantine_positions with an explicit reason_code (100% partition).
--   - Conflicting duplicates (same key, different exposure/attributes) are
--     quarantined in full rather than silently picking one copy.
--   - Exact duplicates promote the earliest deterministic row and quarantine
--     extra copies as EXACT_DUPLICATE.
-- =============================================================================

-- @name: reset_fact_and_quarantine
-- Purpose: Clear promoted fact and quarantine tables before re-validating staging.
DELETE FROM fact_positions;
DELETE FROM quarantine_positions;

-- @name: staging_load_summary
-- Purpose: Inspect raw staging counts and unvalidated native exposure.
SELECT
    COUNT(*)                               AS total_staging_rows,
    COUNT(DISTINCT as_of_date)             AS distinct_dates,
    MIN(as_of_date)                        AS min_as_of_date,
    MAX(as_of_date)                        AS max_as_of_date,
    ROUND(COALESCE(SUM(exposure), 0.0), 2) AS raw_total_exposure
FROM stg_positions;

-- @name: promote_clean_positions
-- Purpose: Classify every staging row once into a temp table, promote clean
--          rows (with exposure_base computed via fx_rates) to fact_positions,
--          and route all rejected rows to quarantine_positions with reason_code.
DROP TABLE IF EXISTS temp_classified_staging;

CREATE TEMP TABLE temp_classified_staging AS
WITH cfg AS (
    SELECT
        COALESCE((SELECT as_of_date FROM pipeline_config WHERE config_id = 1), DATE('now')) AS ref_date,
        CAST(
            COALESCE(
                (SELECT threshold_value FROM dq_rules WHERE rule_id = 'DQ06'),
                (SELECT lookback_days FROM pipeline_config WHERE config_id = 1),
                120
            ) AS INTEGER
        ) AS lookback_days,
        COALESCE((SELECT base_currency FROM pipeline_config WHERE config_id = 1), 'USD') AS base_currency
),
row_validated AS (
    SELECT
        s.rowid AS src_rowid,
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
            WHEN s.currency = cfg.base_currency THEN 1.0
            ELSE fx.rate
        END AS fx_rate,
        CASE
            WHEN s.exposure IS NOT NULL
             AND (s.currency = cfg.base_currency OR fx.rate IS NOT NULL)
            THEN ROUND(
                s.exposure * CASE WHEN s.currency = cfg.base_currency THEN 1.0 ELSE fx.rate END,
                2
            )
            ELSE NULL
        END AS exposure_base,
        CASE
            WHEN s.position_id IS NULL OR TRIM(s.position_id) = ''
              OR s.as_of_date IS NULL OR TRIM(s.as_of_date) = ''
              OR s.product_id IS NULL OR TRIM(s.product_id) = ''
              OR s.counterparty_id IS NULL OR TRIM(s.counterparty_id) = ''
              OR s.notional IS NULL
              OR s.market_value IS NULL
              OR s.exposure IS NULL
                THEN 'NULL_CRITICAL_FIELD'
            WHEN s.as_of_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
                THEN 'INVALID_DATE_FORMAT'
            WHEN s.as_of_date > cfg.ref_date
              OR s.as_of_date < DATE(cfg.ref_date, '-' || cfg.lookback_days || ' days')
                THEN 'STALE_OR_FUTURE_DATE'
            WHEN s.notional < 0.0 OR s.market_value < 0.0 OR s.exposure < 0.0
                THEN 'NEGATIVE_AMOUNT'
            WHEN s.currency IS NULL
              OR s.currency NOT IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF', 'CAD', 'AUD', 'SGD', 'HKD')
              OR s.status IS NULL
              OR s.status NOT IN ('ACTIVE', 'SETTLED', 'MATURED', 'CANCELLED')
                THEN 'INVALID_CURRENCY_OR_STATUS'
            WHEN NOT EXISTS (SELECT 1 FROM dim_product AS p WHERE p.product_id = s.product_id)
              OR NOT EXISTS (SELECT 1 FROM dim_counterparty AS c WHERE c.counterparty_id = s.counterparty_id)
                THEN 'ORPHAN_DIMENSION_KEY'
            WHEN s.currency != cfg.base_currency AND fx.rate IS NULL
                THEN 'MISSING_FX_RATE'
            ELSE NULL
        END AS pre_dup_reason
    FROM stg_positions AS s
    CROSS JOIN cfg
    LEFT JOIN fx_rates AS fx
        ON fx.as_of_date = s.as_of_date
       AND fx.from_currency = s.currency
       AND fx.to_currency = cfg.base_currency
),
valid_dup_analysis AS (
    SELECT
        src_rowid,
        COUNT(*) OVER (PARTITION BY position_id, as_of_date)     AS valid_key_count,
        MIN(exposure) OVER (PARTITION BY position_id, as_of_date) AS min_exp,
        MAX(exposure) OVER (PARTITION BY position_id, as_of_date) AS max_exp,
        MIN(product_id) OVER (PARTITION BY position_id, as_of_date) AS min_prod,
        MAX(product_id) OVER (PARTITION BY position_id, as_of_date) AS max_prod,
        MIN(counterparty_id) OVER (PARTITION BY position_id, as_of_date) AS min_cpty,
        MAX(counterparty_id) OVER (PARTITION BY position_id, as_of_date) AS max_cpty,
        MIN(currency) OVER (PARTITION BY position_id, as_of_date) AS min_ccy,
        MAX(currency) OVER (PARTITION BY position_id, as_of_date) AS max_ccy,
        ROW_NUMBER() OVER (
            PARTITION BY position_id, as_of_date
            ORDER BY COALESCE(source_row_number, src_rowid) ASC, src_rowid ASC
        ) AS dup_rn
    FROM row_validated
    WHERE pre_dup_reason IS NULL
)
SELECT
    rv.src_rowid,
    rv.position_id,
    rv.as_of_date,
    rv.product_id,
    rv.counterparty_id,
    rv.notional,
    rv.market_value,
    rv.exposure,
    rv.exposure_base,
    rv.currency,
    rv.status,
    rv.load_id,
    rv.source_row_number,
    CASE
        WHEN rv.pre_dup_reason IS NOT NULL THEN rv.pre_dup_reason
        WHEN vda.valid_key_count > 1
         AND (
             ABS(vda.max_exp - vda.min_exp) > 1e-6
             OR vda.min_prod != vda.max_prod
             OR vda.min_cpty != vda.max_cpty
             OR vda.min_ccy != vda.max_ccy
         )
            THEN 'CONFLICTING_DUPLICATE'
        WHEN vda.valid_key_count > 1 AND vda.dup_rn > 1
            THEN 'EXACT_DUPLICATE'
        ELSE NULL
    END AS reason_code
FROM row_validated AS rv
LEFT JOIN valid_dup_analysis AS vda
    ON vda.src_rowid = rv.src_rowid;

DELETE FROM fact_positions;
DELETE FROM quarantine_positions;

INSERT INTO fact_positions (
    position_id,
    as_of_date,
    product_id,
    counterparty_id,
    notional,
    market_value,
    exposure,
    exposure_base,
    currency,
    status,
    load_id,
    source_row_number
)
SELECT
    position_id,
    as_of_date,
    product_id,
    counterparty_id,
    notional,
    market_value,
    exposure,
    exposure_base,
    currency,
    status,
    load_id,
    source_row_number
FROM temp_classified_staging
WHERE reason_code IS NULL;

INSERT INTO quarantine_positions (
    position_id,
    as_of_date,
    product_id,
    counterparty_id,
    notional,
    market_value,
    exposure,
    exposure_base,
    currency,
    status,
    load_id,
    source_row_number,
    reason_code
)
SELECT
    position_id,
    as_of_date,
    product_id,
    counterparty_id,
    notional,
    market_value,
    exposure,
    exposure_base,
    currency,
    status,
    load_id,
    source_row_number,
    reason_code
FROM temp_classified_staging
WHERE reason_code IS NOT NULL;

DROP TABLE IF EXISTS temp_classified_staging;

-- @name: promotion_summary
-- Purpose: Summarize promoted vs quarantined rows and reconciliation bridge totals.
SELECT
    (SELECT COUNT(*) FROM stg_positions)                                      AS staging_rows,
    (SELECT COUNT(*) FROM fact_positions)                                     AS promoted_rows,
    (SELECT COUNT(*) FROM quarantine_positions)                               AS quarantined_rows,
    ROUND(COALESCE((SELECT SUM(exposure) FROM stg_positions), 0.0), 2)        AS staging_native_exposure,
    ROUND(COALESCE((SELECT SUM(exposure) FROM fact_positions), 0.0), 2)       AS promoted_native_exposure,
    ROUND(COALESCE((SELECT SUM(exposure) FROM quarantine_positions), 0.0), 2) AS quarantined_native_exposure,
    ROUND(COALESCE((SELECT SUM(exposure_base) FROM fact_positions), 0.0), 2)  AS promoted_base_exposure;

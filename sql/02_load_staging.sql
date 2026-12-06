-- =============================================================================
-- File: 02_load_staging.sql
-- Purpose: Staging preparation, validation summary, and clean-row promotion
--          from unconstrained stg_positions into constrained fact_positions.
-- Notes:
--   - Named statements are tagged with `-- @name: <statement_name>` so the
--     thin Python runner executes them directly from this .sql file.
--   - PostgreSQL note: Bulk CSV ingestion would use COPY stg_positions FROM ...
--     and promotion could use INSERT INTO ... ON CONFLICT DO NOTHING.
-- =============================================================================

-- @name: reset_fact_positions
-- Purpose: Clear fact_positions before promoting a fresh validated batch.
DELETE FROM fact_positions;

-- @name: staging_load_summary
-- Purpose: Inspect raw staging counts and unvalidated exposure after ingestion.
SELECT
    COUNT(*)                              AS total_staging_rows,
    COUNT(DISTINCT as_of_date)            AS distinct_dates,
    MIN(as_of_date)                       AS min_as_of_date,
    MAX(as_of_date)                       AS max_as_of_date,
    ROUND(COALESCE(SUM(exposure), 0.0), 2) AS raw_total_exposure
FROM stg_positions;

-- @name: promote_clean_positions
-- Purpose: Promote only records passing all schema, referential, and domain rules,
--          deduplicating composite keys (position_id, as_of_date) deterministically.
WITH valid_candidates AS (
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
        ROW_NUMBER() OVER (
            PARTITION BY s.position_id, s.as_of_date
            ORDER BY s.rowid ASC
        ) AS key_rn
    FROM stg_positions AS s
    WHERE s.position_id IS NOT NULL
      AND TRIM(s.position_id) != ''
      AND s.as_of_date IS NOT NULL
      AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
      AND EXISTS (SELECT 1 FROM dim_product AS p WHERE p.product_id = s.product_id)
      AND EXISTS (SELECT 1 FROM dim_counterparty AS c WHERE c.counterparty_id = s.counterparty_id)
      AND s.notional IS NOT NULL
      AND s.notional >= 0.0
      AND s.market_value IS NOT NULL
      AND s.market_value >= 0.0
      AND s.exposure IS NOT NULL
      AND s.exposure >= 0.0
      AND s.currency IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF', 'CAD', 'AUD', 'SGD', 'HKD')
      AND s.status IN ('ACTIVE', 'SETTLED', 'MATURED', 'CANCELLED')
)
INSERT INTO fact_positions (
    position_id,
    as_of_date,
    product_id,
    counterparty_id,
    notional,
    market_value,
    exposure,
    currency,
    status
)
SELECT
    position_id,
    as_of_date,
    product_id,
    counterparty_id,
    notional,
    market_value,
    exposure,
    currency,
    status
FROM valid_candidates
WHERE key_rn = 1;

-- @name: promotion_summary
-- Purpose: Summarize promoted vs quarantined rows after clean-row promotion.
SELECT
    (SELECT COUNT(*) FROM stg_positions)                                  AS staging_rows,
    (SELECT COUNT(*) FROM fact_positions)                                 AS promoted_rows,
    (SELECT COUNT(*) FROM stg_positions)
        - (SELECT COUNT(*) FROM fact_positions)                           AS quarantined_rows,
    ROUND(COALESCE((SELECT SUM(exposure) FROM stg_positions), 0.0), 2)    AS staging_exposure,
    ROUND(COALESCE((SELECT SUM(exposure) FROM fact_positions), 0.0), 2)   AS promoted_exposure;

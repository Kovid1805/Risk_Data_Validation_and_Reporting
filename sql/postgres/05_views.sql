-- =============================================================================
-- File: sql/postgres/05_views.sql
-- Purpose: PostgreSQL reporting views (mirrors SQLite views with native DATE/NUMERIC)
-- =============================================================================

CREATE OR REPLACE VIEW v_exposure_by_product_day AS
WITH cfg AS (
    SELECT base_currency FROM pipeline_config WHERE config_id = 1
),
daily_fact AS (
    SELECT
        f.product_id,
        f.as_of_date,
        COUNT(*) AS position_count,
        ROUND(SUM(f.notional), 2) AS total_notional,
        ROUND(SUM(f.market_value), 2) AS total_market_value,
        ROUND(SUM(f.exposure), 2) AS native_exposure,
        ROUND(SUM(f.exposure_base), 2) AS total_exposure,
        ROUND(AVG(f.exposure_base), 2) AS avg_exposure
    FROM fact_positions AS f
    GROUP BY f.product_id, f.as_of_date
)
SELECT
    df.as_of_date,
    df.product_id,
    p.product_name,
    p.asset_class,
    p.currency AS product_currency,
    cfg.base_currency,
    df.position_count,
    df.total_notional,
    df.total_market_value,
    df.native_exposure,
    df.total_exposure,
    df.avg_exposure
FROM daily_fact AS df
INNER JOIN dim_product AS p ON p.product_id = df.product_id
CROSS JOIN cfg;

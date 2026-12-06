-- =============================================================================
-- File: sql/postgres/04_reports.sql
-- Purpose: PostgreSQL report extraction queries against views in 05_views.sql
-- =============================================================================

SELECT
    as_of_date,
    product_id,
    product_name,
    asset_class,
    product_currency,
    base_currency,
    position_count,
    total_notional,
    total_market_value,
    native_exposure,
    total_exposure,
    avg_exposure
FROM v_exposure_by_product_day
ORDER BY as_of_date DESC, total_exposure DESC;

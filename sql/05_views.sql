-- =============================================================================
-- File: 05_views.sql
-- Purpose: Analytical risk reporting views built on validated fact_positions.
-- Notes:
--   - All views avoid SELECT * and guard against empty tables / zero divisors.
--   - Thresholds (e.g., DoD alert threshold) are read from pipeline_config.
-- =============================================================================

DROP VIEW IF EXISTS v_top_10_counterparties;
DROP VIEW IF EXISTS v_top_movers;
DROP VIEW IF EXISTS v_dod_change;
DROP VIEW IF EXISTS v_rolling_exposure;
DROP VIEW IF EXISTS v_limit_utilization;
DROP VIEW IF EXISTS v_concentration;
DROP VIEW IF EXISTS v_exposure_by_assetclass_currency;
DROP VIEW IF EXISTS v_exposure_by_product_day;

-- -----------------------------------------------------------------------------
-- View: v_exposure_by_product_day
-- Business Purpose:
--   Daily product-level exposure aggregation showing total exposure, notional,
--   market value, position count, and average position exposure. Serves as the
--   foundational time-series layer for DoD and rolling risk metrics.
-- -----------------------------------------------------------------------------
CREATE VIEW v_exposure_by_product_day AS
WITH daily_fact AS (
    SELECT
        f.product_id,
        f.as_of_date,
        COUNT(*)                               AS position_count,
        ROUND(SUM(f.notional), 2)              AS total_notional,
        ROUND(SUM(f.market_value), 2)          AS total_market_value,
        ROUND(SUM(f.exposure), 2)              AS total_exposure,
        ROUND(AVG(f.exposure), 2)              AS avg_exposure
    FROM fact_positions AS f
    GROUP BY
        f.product_id,
        f.as_of_date
)
SELECT
    df.as_of_date,
    df.product_id,
    p.product_name,
    p.asset_class,
    p.currency                                 AS product_currency,
    df.position_count,
    df.total_notional,
    df.total_market_value,
    df.total_exposure,
    df.avg_exposure
FROM daily_fact AS df
INNER JOIN dim_product AS p
    ON p.product_id = df.product_id;

-- -----------------------------------------------------------------------------
-- View: v_dod_change
-- Business Purpose:
--   Track day-over-day (DoD) exposure shifts per product using LAG(). Computes
--   absolute change, percentage change, and flags moves exceeding the configured
--   threshold in pipeline_config (default 10%). Handles first day & zero prior
--   exposure safely without division-by-zero errors.
-- -----------------------------------------------------------------------------
CREATE VIEW v_dod_change AS
WITH cfg AS (
    SELECT
        COALESCE((SELECT dod_threshold_pct FROM pipeline_config WHERE config_id = 1), 10.0) AS threshold_pct
),
lagged AS (
    SELECT
        e.as_of_date,
        e.product_id,
        e.product_name,
        e.asset_class,
        e.product_currency,
        e.total_exposure                                                AS current_exposure,
        LAG(e.total_exposure) OVER (
            PARTITION BY e.product_id
            ORDER BY e.as_of_date
        )                                                               AS prior_exposure
    FROM v_exposure_by_product_day AS e
),
computed AS (
    SELECT
        l.as_of_date,
        l.product_id,
        l.product_name,
        l.asset_class,
        l.product_currency,
        ROUND(l.current_exposure, 2)                                    AS current_exposure,
        ROUND(l.prior_exposure, 2)                                      AS prior_exposure,
        CASE
            WHEN l.prior_exposure IS NULL THEN NULL
            ELSE ROUND(l.current_exposure - l.prior_exposure, 2)
        END                                                             AS abs_change,
        CASE
            WHEN l.prior_exposure IS NULL OR l.prior_exposure = 0.0 THEN NULL
            ELSE ROUND((l.current_exposure - l.prior_exposure) * 100.0 / l.prior_exposure, 2)
        END                                                             AS pct_change,
        cfg.threshold_pct
    FROM lagged AS l
    CROSS JOIN cfg
)
SELECT
    as_of_date,
    product_id,
    product_name,
    asset_class,
    product_currency,
    current_exposure,
    prior_exposure,
    abs_change,
    pct_change,
    threshold_pct,
    CASE
        WHEN pct_change IS NOT NULL AND ABS(pct_change) > threshold_pct THEN 'ALERT'
        ELSE 'OK'
    END                                                                 AS move_status
FROM computed;

-- -----------------------------------------------------------------------------
-- View: v_top_movers
-- Business Purpose:
--   Highlight the top 5 products ranked by absolute day-over-day exposure
--   change on the latest reporting date for daily risk committee review.
-- -----------------------------------------------------------------------------
CREATE VIEW v_top_movers AS
WITH cfg AS (
    SELECT
        COALESCE((SELECT dod_threshold_pct FROM pipeline_config WHERE config_id = 1), 10.0) AS threshold_pct
),
recent_two_dates AS (
    SELECT DISTINCT as_of_date
    FROM fact_positions
    ORDER BY as_of_date DESC
    LIMIT 2
),
latest_date AS (
    SELECT MAX(as_of_date) AS max_date
    FROM recent_two_dates
),
recent_daily AS (
    SELECT
        f.as_of_date,
        f.product_id,
        SUM(f.exposure) AS total_exposure
    FROM fact_positions AS f
    WHERE f.as_of_date IN (SELECT as_of_date FROM recent_two_dates)
    GROUP BY
        f.as_of_date,
        f.product_id
),
lagged AS (
    SELECT
        r.as_of_date,
        r.product_id,
        p.product_name,
        p.asset_class,
        ROUND(r.total_exposure, 2) AS current_exposure,
        ROUND(
            LAG(r.total_exposure) OVER (
                PARTITION BY r.product_id
                ORDER BY r.as_of_date
            ),
            2
        ) AS prior_exposure
    FROM recent_daily AS r
    INNER JOIN dim_product AS p
        ON p.product_id = r.product_id
),
computed AS (
    SELECT
        l.as_of_date,
        l.product_id,
        l.product_name,
        l.asset_class,
        l.current_exposure,
        l.prior_exposure,
        CASE
            WHEN l.prior_exposure IS NULL THEN NULL
            ELSE ROUND(l.current_exposure - l.prior_exposure, 2)
        END AS abs_change,
        CASE
            WHEN l.prior_exposure IS NULL OR l.prior_exposure = 0.0 THEN NULL
            ELSE ROUND((l.current_exposure - l.prior_exposure) * 100.0 / l.prior_exposure, 2)
        END AS pct_change,
        cfg.threshold_pct
    FROM lagged AS l
    CROSS JOIN cfg
    INNER JOIN latest_date AS ld
        ON l.as_of_date = ld.max_date
    WHERE l.prior_exposure IS NOT NULL
),
ranked_movers AS (
    SELECT
        as_of_date,
        product_id,
        product_name,
        asset_class,
        current_exposure,
        prior_exposure,
        abs_change,
        pct_change,
        CASE
            WHEN pct_change IS NOT NULL AND ABS(pct_change) > threshold_pct THEN 'ALERT'
            ELSE 'OK'
        END AS move_status,
        RANK() OVER (
            ORDER BY ABS(abs_change) DESC, product_id ASC
        ) AS mover_rank
    FROM computed
)
SELECT
    mover_rank,
    as_of_date,
    product_id,
    product_name,
    asset_class,
    current_exposure,
    prior_exposure,
    abs_change,
    pct_change,
    move_status
FROM ranked_movers
WHERE mover_rank <= 5;

-- -----------------------------------------------------------------------------
-- View: v_limit_utilization
-- Business Purpose:
--   Monitor latest-date exposure per product against approved risk_limits.
--   Classifies utilization into OK (<=80%), WARNING (>80% to 100%), and
--   BREACH (>100%) for limit governance and escalation.
-- -----------------------------------------------------------------------------
CREATE VIEW v_limit_utilization AS
WITH latest_date AS (
    SELECT MAX(as_of_date) AS max_date
    FROM fact_positions
),
latest_exposure AS (
    SELECT
        f.product_id,
        SUM(f.exposure) AS current_exposure
    FROM fact_positions AS f
    WHERE f.as_of_date = (SELECT MAX(as_of_date) FROM fact_positions)
    GROUP BY f.product_id
),
utilization_calc AS (
    SELECT
        ld.max_date                                                     AS as_of_date,
        p.product_id,
        p.product_name,
        p.asset_class,
        ROUND(COALESCE(le.current_exposure, 0.0), 2)                    AS current_exposure,
        ROUND(rl.limit_amount, 2)                                       AS limit_amount,
        CASE
            WHEN rl.limit_amount > 0.0
            THEN COALESCE(le.current_exposure, 0.0) * 100.0 / rl.limit_amount
            ELSE 0.0
        END                                                             AS raw_utilization_pct
    FROM risk_limits AS rl
    INNER JOIN dim_product AS p
        ON p.product_id = rl.product_id
    CROSS JOIN latest_date AS ld
    LEFT JOIN latest_exposure AS le
        ON le.product_id = rl.product_id
    WHERE ld.max_date IS NOT NULL
)
SELECT
    as_of_date,
    product_id,
    product_name,
    asset_class,
    current_exposure,
    limit_amount,
    ROUND(limit_amount - current_exposure, 2)                           AS headroom_amount,
    ROUND(raw_utilization_pct, 2)                                       AS utilization_pct,
    CASE
        WHEN raw_utilization_pct > 100.0 THEN 'BREACH'
        WHEN raw_utilization_pct > 80.0  THEN 'WARNING'
        ELSE 'OK'
    END                                                                 AS limit_status
FROM utilization_calc;

-- -----------------------------------------------------------------------------
-- View: v_concentration
-- Business Purpose:
--   Measure portfolio concentration on the latest date across both Product and
--   Counterparty dimensions, computing each entity's share of total exposure,
--   concentration rank, and a Top-10 counterparty indicator.
-- -----------------------------------------------------------------------------
CREATE VIEW v_concentration AS
WITH latest_date AS (
    SELECT MAX(as_of_date) AS max_date
    FROM fact_positions
),
product_agg AS (
    SELECT
        ld.max_date         AS as_of_date,
        'PRODUCT'           AS dimension_type,
        p.product_id        AS entity_id,
        p.product_name      AS entity_name,
        p.asset_class       AS entity_category,
        SUM(f.exposure)     AS total_exposure
    FROM fact_positions AS f
    INNER JOIN latest_date AS ld
        ON ld.max_date IS NOT NULL
    INNER JOIN dim_product AS p
        ON p.product_id = f.product_id
    WHERE f.as_of_date = ld.max_date
    GROUP BY
        ld.max_date,
        p.product_id,
        p.product_name,
        p.asset_class
),
counterparty_agg AS (
    SELECT
        ld.max_date                                  AS as_of_date,
        'COUNTERPARTY'                               AS dimension_type,
        c.counterparty_id                            AS entity_id,
        c.counterparty_name                          AS entity_name,
        c.rating || ' / ' || c.country               AS entity_category,
        SUM(f.exposure)                              AS total_exposure
    FROM fact_positions AS f
    INNER JOIN latest_date AS ld
        ON ld.max_date IS NOT NULL
    INNER JOIN dim_counterparty AS c
        ON c.counterparty_id = f.counterparty_id
    WHERE f.as_of_date = ld.max_date
    GROUP BY
        ld.max_date,
        c.counterparty_id,
        c.counterparty_name,
        c.rating,
        c.country
),
combined AS (
    SELECT
        as_of_date,
        dimension_type,
        entity_id,
        entity_name,
        entity_category,
        total_exposure
    FROM product_agg
    UNION ALL
    SELECT
        as_of_date,
        dimension_type,
        entity_id,
        entity_name,
        entity_category,
        total_exposure
    FROM counterparty_agg
),
ranked AS (
    SELECT
        as_of_date,
        dimension_type,
        entity_id,
        entity_name,
        entity_category,
        ROUND(total_exposure, 2)                                        AS total_exposure,
        ROUND(SUM(total_exposure) OVER (PARTITION BY dimension_type), 2) AS portfolio_total_exposure,
        CASE
            WHEN SUM(total_exposure) OVER (PARTITION BY dimension_type) > 0.0
            THEN ROUND(
                total_exposure * 100.0
                / SUM(total_exposure) OVER (PARTITION BY dimension_type),
                2
            )
            ELSE 0.0
        END                                                             AS share_of_total_pct,
        RANK() OVER (
            PARTITION BY dimension_type
            ORDER BY total_exposure DESC, entity_id ASC
        )                                                               AS concentration_rank
    FROM combined
)
SELECT
    as_of_date,
    dimension_type,
    concentration_rank,
    entity_id,
    entity_name,
    entity_category,
    total_exposure,
    portfolio_total_exposure,
    share_of_total_pct,
    CASE
        WHEN dimension_type = 'COUNTERPARTY' AND concentration_rank <= 10 THEN 'YES'
        ELSE 'NO'
    END                                                                 AS is_top_10_counterparty
FROM ranked;

-- -----------------------------------------------------------------------------
-- View: v_top_10_counterparties
-- Business Purpose:
--   Focused view of the top 10 counterparties by latest-date exposure and their
--   cumulative share of total counterparty exposure.
-- -----------------------------------------------------------------------------
CREATE VIEW v_top_10_counterparties AS
SELECT
    as_of_date,
    concentration_rank,
    entity_id       AS counterparty_id,
    entity_name     AS counterparty_name,
    entity_category AS rating_country,
    total_exposure,
    share_of_total_pct,
    ROUND(
        SUM(share_of_total_pct) OVER (ORDER BY concentration_rank, entity_id),
        2
    )               AS cumulative_share_pct
FROM v_concentration
WHERE dimension_type = 'COUNTERPARTY'
  AND concentration_rank <= 10;

-- -----------------------------------------------------------------------------
-- View: v_rolling_exposure
-- Business Purpose:
--   Smooth short-term volatility by computing the 5-day rolling average and
--   5-day rolling peak (max) exposure per product across the reporting horizon.
-- -----------------------------------------------------------------------------
CREATE VIEW v_rolling_exposure AS
SELECT
    as_of_date,
    product_id,
    product_name,
    asset_class,
    total_exposure,
    ROUND(
        AVG(total_exposure) OVER (
            PARTITION BY product_id
            ORDER BY as_of_date
            ROWS BETWEEN 4 PRECEDING AND CURRENT ROW
        ),
        2
    ) AS rolling_5d_avg,
    ROUND(
        MAX(total_exposure) OVER (
            PARTITION BY product_id
            ORDER BY as_of_date
            ROWS BETWEEN 4 PRECEDING AND CURRENT ROW
        ),
        2
    ) AS rolling_5d_max
FROM v_exposure_by_product_day;

-- -----------------------------------------------------------------------------
-- View: v_exposure_by_assetclass_currency
-- Business Purpose:
--   Pivot-style executive matrix of latest-date exposure broken down by Asset
--   Class across major settlement currencies, plus total exposure and share %.
-- -----------------------------------------------------------------------------
CREATE VIEW v_exposure_by_assetclass_currency AS
WITH latest_date AS (
    SELECT MAX(as_of_date) AS max_date
    FROM fact_positions
),
grouped AS (
    SELECT
        ld.max_date                                                                  AS as_of_date,
        p.asset_class,
        COUNT(*)                                                                     AS position_count,
        ROUND(SUM(CASE WHEN f.currency = 'USD' THEN f.exposure ELSE 0.0 END), 2)     AS usd_exposure,
        ROUND(SUM(CASE WHEN f.currency = 'EUR' THEN f.exposure ELSE 0.0 END), 2)     AS eur_exposure,
        ROUND(SUM(CASE WHEN f.currency = 'GBP' THEN f.exposure ELSE 0.0 END), 2)     AS gbp_exposure,
        ROUND(SUM(CASE WHEN f.currency = 'JPY' THEN f.exposure ELSE 0.0 END), 2)     AS jpy_exposure,
        ROUND(SUM(CASE WHEN f.currency = 'CHF' THEN f.exposure ELSE 0.0 END), 2)     AS chf_exposure,
        ROUND(SUM(CASE WHEN f.currency NOT IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF')
                       THEN f.exposure ELSE 0.0 END), 2)                             AS other_ccy_exposure,
        ROUND(SUM(f.exposure), 2)                                                    AS total_exposure
    FROM fact_positions AS f
    INNER JOIN latest_date AS ld
        ON ld.max_date IS NOT NULL
    INNER JOIN dim_product AS p
        ON p.product_id = f.product_id
    WHERE f.as_of_date = ld.max_date
    GROUP BY
        ld.max_date,
        p.asset_class
)
SELECT
    as_of_date,
    asset_class,
    position_count,
    usd_exposure,
    eur_exposure,
    gbp_exposure,
    jpy_exposure,
    chf_exposure,
    other_ccy_exposure,
    total_exposure,
    CASE
        WHEN SUM(total_exposure) OVER () > 0.0
        THEN ROUND(total_exposure * 100.0 / SUM(total_exposure) OVER (), 2)
        ELSE 0.0
    END AS share_of_total_pct
FROM grouped;

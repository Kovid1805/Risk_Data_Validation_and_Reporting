-- =============================================================================
-- File: 05_views.sql
-- Purpose: Analytical risk reporting views built on validated fact_positions
--          and quarantine_positions, with all totals normalized to base_currency.
-- Notes:
--   - All views avoid SELECT * and guard against empty tables / zero divisors.
--   - Thresholds & base_currency are read from pipeline_config.
-- =============================================================================

DROP VIEW IF EXISTS v_dq_check_trends;
DROP VIEW IF EXISTS v_dq_pass_rate_history;
DROP VIEW IF EXISTS v_counterparty_limit_utilization;
DROP VIEW IF EXISTS v_reconciliation_bridge;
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
--   Daily product-level exposure aggregation in pipeline base_currency,
--   alongside native exposure, notional, market value, and position counts.
-- -----------------------------------------------------------------------------
CREATE VIEW v_exposure_by_product_day AS
WITH cfg AS (
    SELECT COALESCE((SELECT base_currency FROM pipeline_config WHERE config_id = 1), 'USD') AS base_currency
),
daily_fact AS (
    SELECT
        f.product_id,
        f.as_of_date,
        COUNT(*)                               AS position_count,
        ROUND(SUM(f.notional), 2)              AS total_notional,
        ROUND(SUM(f.market_value), 2)          AS total_market_value,
        ROUND(SUM(f.exposure), 2)              AS native_exposure,
        ROUND(SUM(f.exposure_base), 2)         AS total_exposure,
        ROUND(AVG(f.exposure_base), 2)         AS avg_exposure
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
    cfg.base_currency                          AS base_currency,
    df.position_count,
    df.total_notional,
    df.total_market_value,
    df.native_exposure,
    df.total_exposure,
    df.avg_exposure
FROM daily_fact AS df
INNER JOIN dim_product AS p
    ON p.product_id = df.product_id
CROSS JOIN cfg;

-- -----------------------------------------------------------------------------
-- View: v_dod_change
-- Business Purpose:
--   Track day-over-day (DoD) base-currency exposure shifts per product using LAG().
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
        e.base_currency,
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
        l.base_currency,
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
        COALESCE(pdt.dod_threshold_pct, cfg.threshold_pct)              AS threshold_pct
    FROM lagged AS l
    CROSS JOIN cfg
    LEFT JOIN product_dod_thresholds AS pdt
        ON pdt.product_id = l.product_id
)
SELECT
    as_of_date,
    product_id,
    product_name,
    asset_class,
    product_currency,
    base_currency,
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
--   Top 5 products ranked by absolute DoD base-currency change on the latest date.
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
        SUM(f.exposure_base) AS total_exposure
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
        COALESCE(pdt.dod_threshold_pct, cfg.threshold_pct) AS threshold_pct
    FROM lagged AS l
    CROSS JOIN cfg
    LEFT JOIN product_dod_thresholds AS pdt
        ON pdt.product_id = l.product_id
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
--   Monitor latest-date base-currency exposure per product against risk_limits.
-- -----------------------------------------------------------------------------
CREATE VIEW v_limit_utilization AS
WITH latest_date AS (
    SELECT MAX(as_of_date) AS max_date
    FROM fact_positions
),
latest_exposure AS (
    SELECT
        f.product_id,
        SUM(f.exposure_base) AS current_exposure
    FROM fact_positions AS f
    WHERE f.as_of_date = (SELECT MAX(as_of_date) FROM fact_positions)
    GROUP BY f.product_id
),
active_limits AS (
    SELECT
        rl.product_id,
        rl.limit_amount,
        rl.effective_from,
        rl.effective_to,
        ROW_NUMBER() OVER (
            PARTITION BY rl.product_id
            ORDER BY rl.effective_from DESC, rl.limit_id DESC
        ) AS lim_rn
    FROM risk_limits AS rl
    CROSS JOIN latest_date AS ld
    WHERE ld.max_date IS NOT NULL
      AND rl.effective_from <= ld.max_date
      AND (rl.effective_to IS NULL OR rl.effective_to >= ld.max_date)
),
utilization_calc AS (
    SELECT
        ld.max_date                                                     AS as_of_date,
        p.product_id,
        p.product_name,
        p.asset_class,
        al.effective_from,
        al.effective_to,
        ROUND(COALESCE(le.current_exposure, 0.0), 2)                    AS current_exposure,
        ROUND(al.limit_amount, 2)                                       AS limit_amount,
        CASE
            WHEN al.limit_amount > 0.0
            THEN COALESCE(le.current_exposure, 0.0) * 100.0 / al.limit_amount
            ELSE 0.0
        END                                                             AS raw_utilization_pct
    FROM active_limits AS al
    INNER JOIN dim_product AS p
        ON p.product_id = al.product_id
    CROSS JOIN latest_date AS ld
    LEFT JOIN latest_exposure AS le
        ON le.product_id = al.product_id
    WHERE al.lim_rn = 1
)
SELECT
    as_of_date,
    product_id,
    product_name,
    asset_class,
    effective_from,
    effective_to,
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
--   Measure portfolio base-currency concentration on the latest date across
--   Product and Counterparty dimensions.
-- -----------------------------------------------------------------------------
CREATE VIEW v_concentration AS
WITH latest_date AS (
    SELECT MAX(as_of_date) AS max_date
    FROM fact_positions
),
product_agg AS (
    SELECT
        ld.max_date              AS as_of_date,
        'PRODUCT'                AS dimension_type,
        p.product_id             AS entity_id,
        p.product_name           AS entity_name,
        p.asset_class            AS entity_category,
        SUM(f.exposure_base)     AS total_exposure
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
        SUM(f.exposure_base)                         AS total_exposure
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
        ROUND(total_exposure, 2)                                         AS total_exposure,
        ROUND(SUM(total_exposure) OVER (PARTITION BY dimension_type), 2) AS portfolio_total_exposure,
        CASE
            WHEN SUM(total_exposure) OVER (PARTITION BY dimension_type) > 0.0
            THEN ROUND(
                total_exposure * 100.0
                / SUM(total_exposure) OVER (PARTITION BY dimension_type),
                2
            )
            ELSE 0.0
        END                                                              AS share_of_total_pct,
        RANK() OVER (
            PARTITION BY dimension_type
            ORDER BY total_exposure DESC, entity_id ASC
        )                                                                AS concentration_rank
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
-- -----------------------------------------------------------------------------
CREATE VIEW v_rolling_exposure AS
SELECT
    as_of_date,
    product_id,
    product_name,
    asset_class,
    base_currency,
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
--   Pivot-style matrix of latest-date base-currency exposure by Asset Class
--   broken out by source position settlement currency.
-- -----------------------------------------------------------------------------
CREATE VIEW v_exposure_by_assetclass_currency AS
WITH latest_date AS (
    SELECT MAX(as_of_date) AS max_date
    FROM fact_positions
),
grouped AS (
    SELECT
        ld.max_date                                                                      AS as_of_date,
        p.asset_class,
        COUNT(*)                                                                         AS position_count,
        ROUND(SUM(CASE WHEN f.currency = 'USD' THEN f.exposure_base ELSE 0.0 END), 2)    AS usd_exposure,
        ROUND(SUM(CASE WHEN f.currency = 'EUR' THEN f.exposure_base ELSE 0.0 END), 2)    AS eur_exposure,
        ROUND(SUM(CASE WHEN f.currency = 'GBP' THEN f.exposure_base ELSE 0.0 END), 2)    AS gbp_exposure,
        ROUND(SUM(CASE WHEN f.currency = 'JPY' THEN f.exposure_base ELSE 0.0 END), 2)    AS jpy_exposure,
        ROUND(SUM(CASE WHEN f.currency = 'CHF' THEN f.exposure_base ELSE 0.0 END), 2)    AS chf_exposure,
        ROUND(SUM(CASE WHEN f.currency NOT IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF')
                       THEN f.exposure_base ELSE 0.0 END), 2)                            AS other_ccy_exposure,
        ROUND(SUM(f.exposure_base), 2)                                                   AS total_exposure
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

-- -----------------------------------------------------------------------------
-- View: v_reconciliation_bridge
-- Business Purpose:
--   Full quantitative bridge showing Staging = Promoted + Quarantined by reason,
--   with explicit Unexplained Variance (expected = 0.00).
-- -----------------------------------------------------------------------------
CREATE VIEW v_reconciliation_bridge AS
WITH stg AS (
    SELECT
        COUNT(*)                              AS row_count,
        ROUND(COALESCE(SUM(exposure), 0.0), 2) AS native_exposure
    FROM stg_positions
),
fact AS (
    SELECT
        COUNT(*)                                   AS row_count,
        ROUND(COALESCE(SUM(exposure), 0.0), 2)      AS native_exposure,
        ROUND(COALESCE(SUM(exposure_base), 0.0), 2) AS base_exposure
    FROM fact_positions
),
quar_by_reason AS (
    SELECT
        reason_code,
        COUNT(*)                                   AS row_count,
        ROUND(COALESCE(SUM(exposure), 0.0), 2)      AS native_exposure,
        ROUND(COALESCE(SUM(exposure_base), 0.0), 2) AS base_exposure
    FROM quarantine_positions
    GROUP BY reason_code
),
quar_tot AS (
    SELECT
        COALESCE(SUM(row_count), 0)                AS row_count,
        ROUND(COALESCE(SUM(native_exposure), 0.0), 2) AS native_exposure
    FROM quar_by_reason
)
SELECT
    1                                AS sort_order,
    'STAGING_TOTAL'                  AS bridge_step,
    'RAW_FEED'                       AS reason_code,
    stg.row_count                    AS row_count,
    stg.native_exposure              AS native_exposure,
    NULL                             AS base_exposure
FROM stg
UNION ALL
SELECT
    2,
    'PROMOTED_CLEAN',
    'VALIDATED',
    fact.row_count,
    fact.native_exposure,
    fact.base_exposure
FROM fact
UNION ALL
SELECT
    3,
    'QUARANTINED',
    q.reason_code,
    q.row_count,
    q.native_exposure,
    q.base_exposure
FROM quar_by_reason AS q
UNION ALL
SELECT
    4,
    'UNEXPLAINED_VARIANCE',
    'CHECK',
    stg.row_count - (fact.row_count + quar_tot.row_count),
    ROUND(stg.native_exposure - (fact.native_exposure + quar_tot.native_exposure), 2),
    NULL
FROM stg
CROSS JOIN fact
CROSS JOIN quar_tot;

-- -----------------------------------------------------------------------------
-- View: v_counterparty_limit_utilization
-- Business Purpose:
--   Monitor optional counterparty exposure limits on the latest reporting date.
-- -----------------------------------------------------------------------------
CREATE VIEW v_counterparty_limit_utilization AS
WITH latest_date AS (
    SELECT MAX(as_of_date) AS max_date
    FROM fact_positions
),
latest_cpty_exp AS (
    SELECT
        f.counterparty_id,
        SUM(f.exposure_base) AS current_exposure
    FROM fact_positions AS f
    WHERE f.as_of_date = (SELECT MAX(as_of_date) FROM fact_positions)
    GROUP BY f.counterparty_id
),
active_limits AS (
    SELECT
        cl.counterparty_id,
        cl.limit_amount,
        cl.effective_from,
        cl.effective_to,
        ROW_NUMBER() OVER (
            PARTITION BY cl.counterparty_id
            ORDER BY cl.effective_from DESC, cl.limit_id DESC
        ) AS lim_rn
    FROM counterparty_limits AS cl
    CROSS JOIN latest_date AS ld
    WHERE ld.max_date IS NOT NULL
      AND cl.effective_from <= ld.max_date
      AND (cl.effective_to IS NULL OR cl.effective_to >= ld.max_date)
),
calc AS (
    SELECT
        ld.max_date                                 AS as_of_date,
        c.counterparty_id,
        c.counterparty_name,
        c.rating,
        c.country,
        al.effective_from,
        al.effective_to,
        ROUND(COALESCE(le.current_exposure, 0.0), 2) AS current_exposure,
        ROUND(al.limit_amount, 2)                    AS limit_amount,
        CASE
            WHEN al.limit_amount > 0.0
            THEN COALESCE(le.current_exposure, 0.0) * 100.0 / al.limit_amount
            ELSE 0.0
        END                                          AS raw_util_pct
    FROM active_limits AS al
    INNER JOIN dim_counterparty AS c
        ON c.counterparty_id = al.counterparty_id
    CROSS JOIN latest_date AS ld
    LEFT JOIN latest_cpty_exp AS le
        ON le.counterparty_id = al.counterparty_id
    WHERE al.lim_rn = 1
)
SELECT
    as_of_date,
    counterparty_id,
    counterparty_name,
    rating,
    country,
    effective_from,
    effective_to,
    current_exposure,
    limit_amount,
    ROUND(limit_amount - current_exposure, 2) AS headroom_amount,
    ROUND(raw_util_pct, 2)                    AS utilization_pct,
    CASE
        WHEN raw_util_pct > 100.0 THEN 'BREACH'
        WHEN raw_util_pct > 80.0  THEN 'WARNING'
        ELSE 'OK'
    END                                       AS limit_status
FROM calc;

-- -----------------------------------------------------------------------------
-- View: v_dq_pass_rate_history
-- Business Purpose:
--   Track 30-day pipeline DQ pass-rate history across audit runs.
-- -----------------------------------------------------------------------------
CREATE VIEW v_dq_pass_rate_history AS
SELECT
    run_id,
    SUBSTR(run_timestamp, 1, 10)                                            AS run_date,
    run_timestamp,
    MAX(config_version)                                                     AS config_version,
    COUNT(*)                                                                AS total_checks,
    SUM(CASE WHEN status = 'PASS' THEN 1 ELSE 0 END)                        AS pass_count,
    SUM(CASE WHEN status = 'FAIL' THEN 1 ELSE 0 END)                        AS fail_count,
    SUM(CASE WHEN status = 'FAIL' AND severity = 'CRITICAL' THEN 1 ELSE 0 END) AS critical_fails,
    ROUND(
        SUM(CASE WHEN status = 'PASS' THEN 1.0 ELSE 0.0 END) * 100.0 / COUNT(*),
        2
    )                                                                       AS pass_rate_pct
FROM dq_check_results
WHERE SUBSTR(run_timestamp, 1, 10) >= DATE('now', '-30 days')
GROUP BY
    run_id,
    run_timestamp
ORDER BY run_timestamp ASC;

-- -----------------------------------------------------------------------------
-- View: v_dq_check_trends
-- Business Purpose:
--   Per-check failure trend over the last 30 days across runs.
-- -----------------------------------------------------------------------------
CREATE VIEW v_dq_check_trends AS
SELECT
    check_id,
    check_name,
    COUNT(*)                                         AS run_count,
    SUM(CASE WHEN status = 'FAIL' THEN 1 ELSE 0 END) AS fail_runs,
    ROUND(AVG(failed_row_count), 2)                  AS avg_failed_rows,
    MAX(failed_row_count)                            AS max_failed_rows,
    ROUND(
        SUM(CASE WHEN status = 'PASS' THEN 1.0 ELSE 0.0 END) * 100.0 / COUNT(*),
        2
    )                                                AS check_pass_rate_pct
FROM dq_check_results
WHERE SUBSTR(run_timestamp, 1, 10) >= DATE('now', '-30 days')
GROUP BY
    check_id,
    check_name
ORDER BY check_id ASC;

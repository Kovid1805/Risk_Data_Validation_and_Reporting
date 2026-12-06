-- =============================================================================
-- File: 04_reports.sql
-- Purpose: Named report extraction queries and EXPLAIN QUERY PLAN diagnostics
--          against the reporting views defined in 05_views.sql.
-- =============================================================================

-- @name: rpt_summary
-- Purpose: Executive pipeline summary combining latest base-currency exposure,
--          DQ status, quarantine totals, and limit breach counts.
WITH cfg AS (
    SELECT
        COALESCE((SELECT base_currency FROM pipeline_config WHERE config_id = 1), 'USD') AS base_currency,
        COALESCE((SELECT config_version FROM pipeline_config WHERE config_id = 1), 1)    AS config_version
),
pub AS (
    SELECT
        COALESCE((SELECT publish_status FROM report_publications WHERE run_id = :run_id LIMIT 1), 'DRAFT') AS publish_status,
        (SELECT approved_by FROM report_publications WHERE run_id = :run_id LIMIT 1)                      AS approved_by,
        (SELECT approval_reason FROM report_publications WHERE run_id = :run_id LIMIT 1)                  AS approval_reason
),
latest_dt AS (
    SELECT MAX(as_of_date) AS latest_as_of_date
    FROM fact_positions
),
latest_fact AS (
    SELECT
        COUNT(*)                          AS latest_position_count,
        COALESCE(SUM(exposure_base), 0.0) AS latest_total_exposure
    FROM fact_positions AS f
    INNER JOIN latest_dt AS ld
        ON f.as_of_date = ld.latest_as_of_date
),
dq_agg AS (
    SELECT
        SUM(CASE WHEN status = 'PASS' THEN 1 ELSE 0 END)                            AS dq_pass_count,
        SUM(CASE WHEN status = 'FAIL' THEN 1 ELSE 0 END)                            AS dq_fail_count,
        SUM(CASE WHEN status = 'FAIL' AND severity = 'CRITICAL' THEN 1 ELSE 0 END)  AS critical_fail_count,
        SUM(CASE WHEN status = 'FAIL' AND severity = 'WARNING' THEN 1 ELSE 0 END)   AS warning_fail_count
    FROM dq_check_results
    WHERE run_id = :run_id
),
lim_agg AS (
    SELECT
        SUM(CASE WHEN limit_status = 'BREACH' THEN 1 ELSE 0 END)  AS limit_breach_count,
        SUM(CASE WHEN limit_status = 'WARNING' THEN 1 ELSE 0 END) AS limit_warning_count
    FROM v_limit_utilization
)
SELECT
    :run_id                                                              AS run_id,
    :run_timestamp                                                       AS run_timestamp,
    cfg.config_version                                                   AS config_version,
    pub.publish_status                                                   AS publish_status,
    pub.approved_by                                                      AS approved_by,
    pub.approval_reason                                                  AS approval_reason,
    cfg.base_currency                                                    AS base_currency,
    COALESCE(ld.latest_as_of_date, 'N/A')                                AS latest_as_of_date,
    (SELECT COUNT(*) FROM stg_positions)                                 AS staging_row_count,
    (SELECT COUNT(*) FROM fact_positions)                                AS promoted_row_count,
    (SELECT COUNT(*) FROM quarantine_positions)                          AS quarantined_row_count,
    COALESCE(lf.latest_position_count, 0)                                AS latest_position_count,
    ROUND(COALESCE(lf.latest_total_exposure, 0.0), 2)                    AS latest_total_exposure,
    COALESCE(dq.dq_pass_count, 0)                                        AS dq_pass_count,
    COALESCE(dq.dq_fail_count, 0)                                        AS dq_fail_count,
    COALESCE(dq.critical_fail_count, 0)                                  AS critical_fail_count,
    COALESCE(dq.warning_fail_count, 0)                                   AS warning_fail_count,
    CASE
        WHEN COALESCE(dq.critical_fail_count, 0) > 0 THEN 'FAIL'
        ELSE 'PASS'
    END                                                                  AS overall_dq_status,
    COALESCE(la.limit_breach_count, 0)                                   AS limit_breach_count,
    COALESCE(la.limit_warning_count, 0)                                  AS limit_warning_count
FROM cfg
CROSS JOIN pub
CROSS JOIN latest_dt AS ld
CROSS JOIN latest_fact AS lf
CROSS JOIN dq_agg AS dq
CROSS JOIN lim_agg AS la;

-- @name: rpt_dq_results
-- Purpose: Extract full DQ audit evidence for the current pipeline run.
SELECT
    run_id,
    run_timestamp,
    check_id,
    check_name,
    severity,
    status,
    failed_row_count,
    details
FROM dq_check_results
WHERE run_id = :run_id
ORDER BY check_id;

-- @name: rpt_reconciliation_bridge
-- Purpose: Export the full Staging -> Promoted + Quarantined (by reason) bridge.
SELECT
    bridge_step,
    reason_code,
    row_count,
    native_exposure,
    base_exposure
FROM v_reconciliation_bridge
ORDER BY sort_order ASC, row_count DESC;

-- @name: rpt_exposure_by_product
-- Purpose: Export daily base-currency & native exposure by product.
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
ORDER BY
    as_of_date DESC,
    total_exposure DESC;

-- @name: rpt_dod_change
-- Purpose: Export day-over-day product base-currency exposure moves.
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
    move_status
FROM v_dod_change
ORDER BY
    as_of_date DESC,
    ABS(COALESCE(abs_change, 0.0)) DESC,
    product_id;

-- @name: rpt_top_movers
-- Purpose: Export top 5 products by absolute DoD move on the latest date.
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
FROM v_top_movers
ORDER BY mover_rank ASC;

-- @name: rpt_limit_utilization
-- Purpose: Export latest-date limit utilization ordered by highest utilization %.
SELECT
    as_of_date,
    product_id,
    product_name,
    asset_class,
    current_exposure,
    limit_amount,
    headroom_amount,
    utilization_pct,
    limit_status
FROM v_limit_utilization
ORDER BY
    utilization_pct DESC,
    product_id ASC;

-- @name: rpt_concentration
-- Purpose: Export exposure share by product and by counterparty on latest date.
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
    is_top_10_counterparty
FROM v_concentration
ORDER BY
    dimension_type ASC,
    concentration_rank ASC;

-- @name: rpt_top_10_counterparties
-- Purpose: Export top 10 counterparties and cumulative concentration share.
SELECT
    as_of_date,
    concentration_rank,
    counterparty_id,
    counterparty_name,
    rating_country,
    total_exposure,
    share_of_total_pct,
    cumulative_share_pct
FROM v_top_10_counterparties
ORDER BY concentration_rank ASC;

-- @name: rpt_rolling_exposure
-- Purpose: Export 5-day rolling average and rolling peak exposure per product.
SELECT
    as_of_date,
    product_id,
    product_name,
    asset_class,
    base_currency,
    total_exposure,
    rolling_5d_avg,
    rolling_5d_max
FROM v_rolling_exposure
ORDER BY
    as_of_date DESC,
    product_id ASC;

-- @name: rpt_assetclass_currency
-- Purpose: Export pivot-style base-currency exposure matrix by asset class and source currency.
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
    share_of_total_pct
FROM v_exposure_by_assetclass_currency
ORDER BY total_exposure DESC;

-- @name: rpt_counterparty_limits
-- Purpose: Export optional counterparty risk limit utilization.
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
    headroom_amount,
    utilization_pct,
    limit_status
FROM v_counterparty_limit_utilization
ORDER BY utilization_pct DESC, counterparty_id ASC;

-- @name: rpt_compare_dates
-- Purpose: Compare product exposures and position counts between any two dates.
WITH date_a_exp AS (
    SELECT
        product_id,
        product_name,
        asset_class,
        position_count AS positions_a,
        total_exposure AS exposure_a
    FROM v_exposure_by_product_day
    WHERE as_of_date = :date_a
),
date_b_exp AS (
    SELECT
        product_id,
        product_name,
        asset_class,
        position_count AS positions_b,
        total_exposure AS exposure_b
    FROM v_exposure_by_product_day
    WHERE as_of_date = :date_b
)
SELECT
    p.product_id,
    p.product_name,
    p.asset_class,
    COALESCE(a.positions_a, 0) AS positions_a,
    COALESCE(b.positions_b, 0) AS positions_b,
    ROUND(COALESCE(a.exposure_a, 0.0), 2) AS exposure_a,
    ROUND(COALESCE(b.exposure_b, 0.0), 2) AS exposure_b,
    ROUND(COALESCE(b.exposure_b, 0.0) - COALESCE(a.exposure_a, 0.0), 2) AS abs_diff,
    CASE
        WHEN COALESCE(a.exposure_a, 0.0) > 0.0
        THEN ROUND((COALESCE(b.exposure_b, 0.0) - a.exposure_a) * 100.0 / a.exposure_a, 2)
        ELSE NULL
    END AS pct_diff
FROM dim_product AS p
LEFT JOIN date_a_exp AS a ON a.product_id = p.product_id
LEFT JOIN date_b_exp AS b ON b.product_id = p.product_id
WHERE a.product_id IS NOT NULL OR b.product_id IS NOT NULL
ORDER BY ABS(COALESCE(b.exposure_b, 0.0) - COALESCE(a.exposure_a, 0.0)) DESC, p.product_id ASC;

-- =============================================================================
-- Query Plan Diagnostics for the Two Heaviest Analytical / DQ Queries
-- =============================================================================

-- @name: explain_heavy_query_1
EXPLAIN QUERY PLAN
SELECT
    as_of_date,
    product_id,
    current_exposure,
    prior_exposure,
    abs_change,
    pct_change,
    move_status
FROM v_dod_change
ORDER BY as_of_date DESC, product_id;

-- @name: explain_heavy_query_2
EXPLAIN QUERY PLAN
WITH valid_exposures AS (
    SELECT
        s.rowid AS staging_rowid,
        s.position_id,
        s.as_of_date,
        s.product_id,
        s.exposure
    FROM stg_positions AS s
    WHERE s.position_id IS NOT NULL
      AND TRIM(s.position_id) != ''
      AND s.as_of_date IS NOT NULL
      AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
      AND s.product_id IS NOT NULL
      AND TRIM(s.product_id) != ''
      AND s.exposure IS NOT NULL
      AND s.exposure >= 0.0
),
product_stats AS (
    SELECT
        product_id,
        COUNT(*) AS sample_count,
        AVG(exposure) AS mean_exposure,
        MAX(0.0, AVG(exposure * exposure) - AVG(exposure) * AVG(exposure)) AS variance_exposure
    FROM valid_exposures
    GROUP BY product_id
),
position_dod AS (
    SELECT
        staging_rowid,
        position_id,
        as_of_date,
        product_id,
        exposure,
        LAG(exposure) OVER (PARTITION BY position_id ORDER BY as_of_date, staging_rowid) AS prev_pos_exposure
    FROM valid_exposures
)
SELECT
    p.staging_rowid,
    p.position_id,
    p.as_of_date,
    p.product_id,
    p.exposure
FROM position_dod AS p
INNER JOIN product_stats AS ps
    ON ps.product_id = p.product_id
WHERE (
          ps.sample_count >= 10
          AND ps.variance_exposure > 0.0
          AND (p.exposure - ps.mean_exposure) * (p.exposure - ps.mean_exposure) > 9.0 * ps.variance_exposure
      )
   OR (
          p.prev_pos_exposure IS NOT NULL
          AND p.prev_pos_exposure > 0.0
          AND (p.exposure - p.prev_pos_exposure) / p.prev_pos_exposure > 0.50
      );

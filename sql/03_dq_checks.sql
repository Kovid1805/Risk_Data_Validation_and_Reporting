-- =============================================================================
-- File: 03_dq_checks.sql
-- Purpose: Data Quality (DQ) validation suite for risk/position staging data
--          and post-promotion reconciliation, plus roll-up logging into
--          dq_check_results.
-- Notes:
--   - Each check DQ01..DQ10 is a standalone named query returning offending rows.
--   - Zero rows returned = PASS; one or more rows returned = FAIL.
--   - DQ01..DQ09 inspect stg_positions before promotion.
--   - DQ10 reconciles stg_positions vs fact_positions after promotion.
-- =============================================================================

-- @name: DQ01
-- @severity: CRITICAL
-- @stage: pre_promote
-- @check_name: Null Check on Critical Columns
-- Purpose: Flag any staging row missing position_id, as_of_date, product_id,
--          counterparty_id, or exposure (NULL or blank string).
SELECT
    s.rowid AS staging_rowid,
    s.position_id,
    s.as_of_date,
    s.product_id,
    s.counterparty_id,
    s.exposure,
    TRIM(
        CASE WHEN s.position_id IS NULL OR TRIM(s.position_id) = '' THEN 'position_id ' ELSE '' END ||
        CASE WHEN s.as_of_date IS NULL OR TRIM(s.as_of_date) = '' THEN 'as_of_date ' ELSE '' END ||
        CASE WHEN s.product_id IS NULL OR TRIM(s.product_id) = '' THEN 'product_id ' ELSE '' END ||
        CASE WHEN s.counterparty_id IS NULL OR TRIM(s.counterparty_id) = '' THEN 'counterparty_id ' ELSE '' END ||
        CASE WHEN s.exposure IS NULL THEN 'exposure ' ELSE '' END
    ) AS missing_columns
FROM stg_positions AS s
WHERE s.position_id IS NULL
   OR TRIM(s.position_id) = ''
   OR s.as_of_date IS NULL
   OR TRIM(s.as_of_date) = ''
   OR s.product_id IS NULL
   OR TRIM(s.product_id) = ''
   OR s.counterparty_id IS NULL
   OR TRIM(s.counterparty_id) = ''
   OR s.exposure IS NULL;

-- @name: DQ02
-- @severity: CRITICAL
-- @stage: pre_promote
-- @check_name: Duplicate Positions (position_id + as_of_date)
-- Purpose: Identify all copies of duplicate (position_id, as_of_date) keys
--          together with the duplicate copy count.
WITH duplicate_keys AS (
    SELECT
        position_id,
        as_of_date,
        COUNT(*) AS copy_count
    FROM stg_positions
    WHERE position_id IS NOT NULL
      AND TRIM(position_id) != ''
      AND as_of_date IS NOT NULL
      AND TRIM(as_of_date) != ''
    GROUP BY
        position_id,
        as_of_date
    HAVING COUNT(*) > 1
)
SELECT
    s.rowid AS staging_rowid,
    s.position_id,
    s.as_of_date,
    s.product_id,
    s.counterparty_id,
    s.exposure,
    d.copy_count
FROM stg_positions AS s
INNER JOIN duplicate_keys AS d
    ON s.position_id = d.position_id
   AND s.as_of_date = d.as_of_date
ORDER BY
    s.as_of_date,
    s.position_id,
    s.rowid;

-- @name: DQ03
-- @severity: CRITICAL
-- @stage: pre_promote
-- @check_name: Negative Monetary Values
-- Purpose: Flag negative notional, market_value, or exposure amounts where
--          non-negative unsigned risk measures are required.
SELECT
    s.rowid AS staging_rowid,
    s.position_id,
    s.as_of_date,
    s.product_id,
    s.notional,
    s.market_value,
    s.exposure,
    TRIM(
        CASE WHEN s.notional < 0.0 THEN 'notional<0 ' ELSE '' END ||
        CASE WHEN s.market_value < 0.0 THEN 'market_value<0 ' ELSE '' END ||
        CASE WHEN s.exposure < 0.0 THEN 'exposure<0 ' ELSE '' END
    ) AS violation_reason
FROM stg_positions AS s
WHERE s.notional < 0.0
   OR s.market_value < 0.0
   OR s.exposure < 0.0;

-- @name: DQ04
-- @severity: CRITICAL
-- @stage: pre_promote
-- @check_name: Orphan Dimension Keys
-- Purpose: Detect staging rows whose product_id or counterparty_id does not
--          exist in dim_product or dim_counterparty.
SELECT
    s.rowid AS staging_rowid,
    s.position_id,
    s.as_of_date,
    s.product_id,
    s.counterparty_id,
    s.exposure,
    CASE
        WHEN (s.product_id IS NOT NULL AND TRIM(s.product_id) != '' AND p.product_id IS NULL)
         AND (s.counterparty_id IS NOT NULL AND TRIM(s.counterparty_id) != '' AND c.counterparty_id IS NULL)
            THEN 'ORPHAN_PRODUCT_AND_COUNTERPARTY'
        WHEN s.product_id IS NOT NULL AND TRIM(s.product_id) != '' AND p.product_id IS NULL
            THEN 'ORPHAN_PRODUCT'
        ELSE 'ORPHAN_COUNTERPARTY'
    END AS orphan_type
FROM stg_positions AS s
LEFT JOIN dim_product AS p
    ON p.product_id = s.product_id
LEFT JOIN dim_counterparty AS c
    ON c.counterparty_id = s.counterparty_id
WHERE (s.product_id IS NOT NULL AND TRIM(s.product_id) != '' AND p.product_id IS NULL)
   OR (s.counterparty_id IS NOT NULL AND TRIM(s.counterparty_id) != '' AND c.counterparty_id IS NULL);

-- @name: DQ05
-- @severity: WARNING
-- @stage: pre_promote
-- @check_name: Missing Business Days
-- Purpose: Detect missing weekday dates between the earliest and latest valid
--          as_of_date in staging using a recursive calendar CTE.
-- PostgreSQL note: Replace recursive CTE + STRFTIME('%w', ...) with
--                  GENERATE_SERIES(min_dt, max_dt, '1 day') and EXTRACT(DOW FROM d).
WITH RECURSIVE date_bounds AS (
    SELECT
        MIN(as_of_date) AS min_date,
        MAX(as_of_date) AS max_date
    FROM stg_positions
    WHERE as_of_date IS NOT NULL
      AND as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
),
calendar_dates (cal_date, max_date) AS (
    SELECT
        min_date,
        max_date
    FROM date_bounds
    WHERE min_date IS NOT NULL
      AND max_date IS NOT NULL
    UNION ALL
    SELECT
        DATE(cal_date, '+1 day'),
        max_date
    FROM calendar_dates
    WHERE cal_date < max_date
),
present_dates AS (
    SELECT DISTINCT as_of_date
    FROM stg_positions
    WHERE as_of_date IS NOT NULL
      AND as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
)
SELECT
    c.cal_date AS missing_business_date,
    CASE CAST(STRFTIME('%w', c.cal_date) AS INTEGER)
        WHEN 1 THEN 'Monday'
        WHEN 2 THEN 'Tuesday'
        WHEN 3 THEN 'Wednesday'
        WHEN 4 THEN 'Thursday'
        WHEN 5 THEN 'Friday'
    END AS day_of_week
FROM calendar_dates AS c
LEFT JOIN present_dates AS p
    ON p.as_of_date = c.cal_date
WHERE CAST(STRFTIME('%w', c.cal_date) AS INTEGER) NOT IN (0, 6)
  AND p.as_of_date IS NULL
ORDER BY c.cal_date;

-- @name: DQ06
-- @severity: WARNING
-- @stage: pre_promote
-- @check_name: Stale or Future Dates
-- Purpose: Flag positions whose as_of_date is after the configured reference date
--          or older than lookback_days prior to the reference date.
-- PostgreSQL note: Use ref_date - (lookback_days || ' days')::INTERVAL.
WITH cfg AS (
    SELECT
        COALESCE((SELECT as_of_date FROM pipeline_config WHERE config_id = 1), DATE('now')) AS ref_date,
        COALESCE((SELECT lookback_days FROM pipeline_config WHERE config_id = 1), 120)     AS lookback_days
)
SELECT
    s.rowid AS staging_rowid,
    s.position_id,
    s.as_of_date,
    s.product_id,
    cfg.ref_date,
    DATE(cfg.ref_date, '-' || cfg.lookback_days || ' days') AS min_expected_date,
    CASE
        WHEN s.as_of_date > cfg.ref_date THEN 'FUTURE_DATE'
        ELSE 'STALE_DATE'
    END AS date_issue
FROM stg_positions AS s
CROSS JOIN cfg
WHERE s.as_of_date IS NOT NULL
  AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
  AND (
      s.as_of_date > cfg.ref_date
      OR s.as_of_date < DATE(cfg.ref_date, '-' || cfg.lookback_days || ' days')
  );

-- @name: DQ07
-- @severity: WARNING
-- @stage: pre_promote
-- @check_name: Exposure Outliers (>3 StdDev or >50% DoD Jump)
-- Purpose: Flag exposures exceeding 3 standard deviations from the product mean
--          or jumping more than +50% day-over-day (at position or product level).
-- PostgreSQL note: Native STDDEV_POP(exposure) can replace AVG(x*x) - AVG(x)*AVG(x).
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
        COUNT(*)                                                  AS sample_count,
        AVG(exposure)                                             AS mean_exposure,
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
        LAG(exposure) OVER (
            PARTITION BY position_id
            ORDER BY as_of_date, staging_rowid
        ) AS prev_pos_exposure
    FROM valid_exposures
),
product_daily AS (
    SELECT
        product_id,
        as_of_date,
        SUM(exposure) AS daily_prod_exposure
    FROM valid_exposures
    GROUP BY
        product_id,
        as_of_date
),
product_dod AS (
    SELECT
        product_id,
        as_of_date,
        daily_prod_exposure,
        LAG(daily_prod_exposure) OVER (
            PARTITION BY product_id
            ORDER BY as_of_date
        ) AS prev_prod_exposure
    FROM product_daily
)
SELECT
    p.staging_rowid,
    p.position_id,
    p.as_of_date,
    p.product_id,
    ROUND(p.exposure, 2)             AS exposure,
    ROUND(ps.mean_exposure, 2)       AS product_mean_exposure,
    ROUND(p.prev_pos_exposure, 2)    AS prev_position_exposure,
    ROUND(pd.prev_prod_exposure, 2)  AS prev_product_exposure,
    TRIM(
        CASE
            WHEN ps.sample_count >= 10
             AND ps.variance_exposure > 0.0
             AND (p.exposure - ps.mean_exposure) * (p.exposure - ps.mean_exposure) > 9.0 * ps.variance_exposure
            THEN 'GT_3_STDDEV '
            ELSE ''
        END ||
        CASE
            WHEN p.prev_pos_exposure IS NOT NULL
             AND p.prev_pos_exposure > 0.0
             AND (p.exposure - p.prev_pos_exposure) / p.prev_pos_exposure > 0.50
            THEN 'POS_DOD_JUMP_GT_50PCT '
            ELSE ''
        END ||
        CASE
            WHEN pd.prev_prod_exposure IS NOT NULL
             AND pd.prev_prod_exposure > 0.0
             AND (pd.daily_prod_exposure - pd.prev_prod_exposure) / pd.prev_prod_exposure > 0.50
            THEN 'PROD_DOD_JUMP_GT_50PCT '
            ELSE ''
        END
    ) AS outlier_reason
FROM position_dod AS p
INNER JOIN product_stats AS ps
    ON ps.product_id = p.product_id
INNER JOIN product_dod AS pd
    ON pd.product_id = p.product_id
   AND pd.as_of_date = p.as_of_date
WHERE (
          ps.sample_count >= 10
          AND ps.variance_exposure > 0.0
          AND (p.exposure - ps.mean_exposure) * (p.exposure - ps.mean_exposure) > 9.0 * ps.variance_exposure
      )
   OR (
          p.prev_pos_exposure IS NOT NULL
          AND p.prev_pos_exposure > 0.0
          AND (p.exposure - p.prev_pos_exposure) / p.prev_pos_exposure > 0.50
      )
   OR (
          pd.prev_prod_exposure IS NOT NULL
          AND pd.prev_prod_exposure > 0.0
          AND (pd.daily_prod_exposure - pd.prev_prod_exposure) / pd.prev_prod_exposure > 0.50
      );

-- @name: DQ08
-- @severity: CRITICAL
-- @stage: pre_promote
-- @check_name: Invalid Currency or Status Codes
-- Purpose: Reject non-ISO/unsupported currency codes and unrecognized lifecycle
--          position statuses prior to promotion.
SELECT
    s.rowid AS staging_rowid,
    s.position_id,
    s.as_of_date,
    s.currency,
    s.status,
    TRIM(
        CASE
            WHEN s.currency IS NULL
              OR s.currency NOT IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF', 'CAD', 'AUD', 'SGD', 'HKD')
            THEN 'INVALID_CURRENCY '
            ELSE ''
        END ||
        CASE
            WHEN s.status IS NULL
              OR s.status NOT IN ('ACTIVE', 'SETTLED', 'MATURED', 'CANCELLED')
            THEN 'INVALID_STATUS '
            ELSE ''
        END
    ) AS domain_violation
FROM stg_positions AS s
WHERE s.currency IS NULL
   OR s.currency NOT IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF', 'CAD', 'AUD', 'SGD', 'HKD')
   OR s.status IS NULL
   OR s.status NOT IN ('ACTIVE', 'SETTLED', 'MATURED', 'CANCELLED');

-- @name: DQ09
-- @severity: WARNING
-- @stage: pre_promote
-- @check_name: Daily Completeness vs Trailing 5-Day Average
-- Purpose: Flag any business date whose staging row count drops by more than 20%
--          compared to the trailing 5-day average row count.
WITH daily_counts AS (
    SELECT
        as_of_date,
        COUNT(*) AS row_count
    FROM stg_positions
    WHERE as_of_date IS NOT NULL
      AND as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    GROUP BY as_of_date
),
with_trailing AS (
    SELECT
        as_of_date,
        row_count,
        AVG(row_count) OVER (
            ORDER BY as_of_date
            ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING
        ) AS trailing_5d_avg,
        COUNT(row_count) OVER (
            ORDER BY as_of_date
            ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING
        ) AS prior_day_count
    FROM daily_counts
)
SELECT
    as_of_date,
    row_count,
    ROUND(trailing_5d_avg, 2) AS trailing_5d_avg,
    ROUND((row_count - trailing_5d_avg) * 100.0 / trailing_5d_avg, 2) AS pct_change_vs_avg
FROM with_trailing
WHERE prior_day_count >= 1
  AND trailing_5d_avg > 0.0
  AND row_count < 0.80 * trailing_5d_avg
ORDER BY as_of_date;

-- @name: DQ10
-- @severity: CRITICAL
-- @stage: post_promote
-- @check_name: Staging vs Fact Exposure Reconciliation
-- Purpose: Reconcile total exposure in stg_positions against fact_positions
--          after clean-row promotion; also quantifies quarantined exposure.
WITH stg_agg AS (
    SELECT
        COUNT(*)                               AS stg_rows,
        COALESCE(SUM(exposure), 0.0)           AS stg_exposure
    FROM stg_positions
),
fact_agg AS (
    SELECT
        COUNT(*)                               AS fact_rows,
        COALESCE(SUM(exposure), 0.0)           AS fact_exposure
    FROM fact_positions
),
reconcile AS (
    SELECT
        stg_agg.stg_rows,
        fact_agg.fact_rows,
        ROUND(stg_agg.stg_exposure, 2)                         AS stg_exposure,
        ROUND(fact_agg.fact_exposure, 2)                       AS fact_exposure,
        ROUND(stg_agg.stg_exposure - fact_agg.fact_exposure, 2) AS exposure_variance
    FROM stg_agg
    CROSS JOIN fact_agg
)
SELECT
    stg_rows,
    fact_rows,
    stg_exposure,
    fact_exposure,
    exposure_variance
FROM reconcile
WHERE ABS(exposure_variance) > 0.01;

-- =============================================================================
-- Roll-up Queries: Insert PASS/FAIL audit records into dq_check_results
-- =============================================================================

-- @name: DQ_ROLLUP_PRE_PROMOTE
-- Purpose: Execute DQ01..DQ09 roll-up counts and insert PASS/FAIL audit rows
--          into dq_check_results before promoting clean records.
WITH RECURSIVE
cfg AS (
    SELECT
        COALESCE((SELECT as_of_date FROM pipeline_config WHERE config_id = 1), DATE('now')) AS ref_date,
        COALESCE((SELECT lookback_days FROM pipeline_config WHERE config_id = 1), 120)     AS lookback_days
),
dq01_fails AS (
    SELECT COUNT(*) AS cnt
    FROM stg_positions
    WHERE position_id IS NULL OR TRIM(position_id) = ''
       OR as_of_date IS NULL OR TRIM(as_of_date) = ''
       OR product_id IS NULL OR TRIM(product_id) = ''
       OR counterparty_id IS NULL OR TRIM(counterparty_id) = ''
       OR exposure IS NULL
),
dq02_dups AS (
    SELECT position_id, as_of_date, COUNT(*) AS copy_count
    FROM stg_positions
    WHERE position_id IS NOT NULL AND TRIM(position_id) != ''
      AND as_of_date IS NOT NULL AND TRIM(as_of_date) != ''
    GROUP BY position_id, as_of_date
    HAVING COUNT(*) > 1
),
dq02_fails AS (
    SELECT COALESCE(SUM(copy_count), 0) AS cnt
    FROM dq02_dups
),
dq03_fails AS (
    SELECT COUNT(*) AS cnt
    FROM stg_positions
    WHERE notional < 0.0 OR market_value < 0.0 OR exposure < 0.0
),
dq04_fails AS (
    SELECT COUNT(*) AS cnt
    FROM stg_positions AS s
    LEFT JOIN dim_product AS p ON p.product_id = s.product_id
    LEFT JOIN dim_counterparty AS c ON c.counterparty_id = s.counterparty_id
    WHERE (s.product_id IS NOT NULL AND TRIM(s.product_id) != '' AND p.product_id IS NULL)
       OR (s.counterparty_id IS NOT NULL AND TRIM(s.counterparty_id) != '' AND c.counterparty_id IS NULL)
),
date_bounds AS (
    SELECT MIN(as_of_date) AS min_date, MAX(as_of_date) AS max_date
    FROM stg_positions
    WHERE as_of_date IS NOT NULL
      AND as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
),
calendar_dates (cal_date, max_date) AS (
    SELECT min_date, max_date
    FROM date_bounds
    WHERE min_date IS NOT NULL AND max_date IS NOT NULL
    UNION ALL
    SELECT DATE(cal_date, '+1 day'), max_date
    FROM calendar_dates
    WHERE cal_date < max_date
),
present_dates AS (
    SELECT DISTINCT as_of_date
    FROM stg_positions
    WHERE as_of_date IS NOT NULL
      AND as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
),
dq05_fails AS (
    SELECT COUNT(*) AS cnt
    FROM calendar_dates AS c
    LEFT JOIN present_dates AS p ON p.as_of_date = c.cal_date
    WHERE CAST(STRFTIME('%w', c.cal_date) AS INTEGER) NOT IN (0, 6)
      AND p.as_of_date IS NULL
),
dq06_fails AS (
    SELECT COUNT(*) AS cnt
    FROM stg_positions AS s
    CROSS JOIN cfg
    WHERE s.as_of_date IS NOT NULL
      AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
      AND (
          s.as_of_date > cfg.ref_date
          OR s.as_of_date < DATE(cfg.ref_date, '-' || cfg.lookback_days || ' days')
      )
),
valid_exposures AS (
    SELECT
        s.rowid AS staging_rowid,
        s.position_id,
        s.as_of_date,
        s.product_id,
        s.exposure
    FROM stg_positions AS s
    WHERE s.position_id IS NOT NULL AND TRIM(s.position_id) != ''
      AND s.as_of_date IS NOT NULL AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
      AND s.product_id IS NOT NULL AND TRIM(s.product_id) != ''
      AND s.exposure IS NOT NULL AND s.exposure >= 0.0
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
),
product_daily AS (
    SELECT product_id, as_of_date, SUM(exposure) AS daily_prod_exposure
    FROM valid_exposures
    GROUP BY product_id, as_of_date
),
product_dod AS (
    SELECT
        product_id,
        as_of_date,
        daily_prod_exposure,
        LAG(daily_prod_exposure) OVER (PARTITION BY product_id ORDER BY as_of_date) AS prev_prod_exposure
    FROM product_daily
),
dq07_fails AS (
    SELECT COUNT(*) AS cnt
    FROM position_dod AS p
    INNER JOIN product_stats AS ps ON ps.product_id = p.product_id
    INNER JOIN product_dod AS pd ON pd.product_id = p.product_id AND pd.as_of_date = p.as_of_date
    WHERE (
              ps.sample_count >= 10
              AND ps.variance_exposure > 0.0
              AND (p.exposure - ps.mean_exposure) * (p.exposure - ps.mean_exposure) > 9.0 * ps.variance_exposure
          )
       OR (
              p.prev_pos_exposure IS NOT NULL
              AND p.prev_pos_exposure > 0.0
              AND (p.exposure - p.prev_pos_exposure) / p.prev_pos_exposure > 0.50
          )
       OR (
              pd.prev_prod_exposure IS NOT NULL
              AND pd.prev_prod_exposure > 0.0
              AND (pd.daily_prod_exposure - pd.prev_prod_exposure) / pd.prev_prod_exposure > 0.50
          )
),
dq08_fails AS (
    SELECT COUNT(*) AS cnt
    FROM stg_positions
    WHERE currency IS NULL
       OR currency NOT IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF', 'CAD', 'AUD', 'SGD', 'HKD')
       OR status IS NULL
       OR status NOT IN ('ACTIVE', 'SETTLED', 'MATURED', 'CANCELLED')
),
daily_counts AS (
    SELECT as_of_date, COUNT(*) AS row_count
    FROM stg_positions
    WHERE as_of_date IS NOT NULL
      AND as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    GROUP BY as_of_date
),
with_trailing AS (
    SELECT
        as_of_date,
        row_count,
        AVG(row_count) OVER (ORDER BY as_of_date ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING) AS trailing_5d_avg,
        COUNT(row_count) OVER (ORDER BY as_of_date ROWS BETWEEN 5 PRECEDING AND 1 PRECEDING) AS prior_day_count
    FROM daily_counts
),
dq09_fails AS (
    SELECT COUNT(*) AS cnt
    FROM with_trailing
    WHERE prior_day_count >= 1
      AND trailing_5d_avg > 0.0
      AND row_count < 0.80 * trailing_5d_avg
),
summary_rows AS (
    SELECT 'DQ01' AS check_id, 'Null Check on Critical Columns' AS check_name, 'CRITICAL' AS severity,
           cnt AS failed_row_count, 'Null/blank values in required fields' AS details FROM dq01_fails
    UNION ALL
    SELECT 'DQ02', 'Duplicate Positions (position_id + as_of_date)', 'CRITICAL',
           cnt, 'Total rows participating in duplicate keys' FROM dq02_fails
    UNION ALL
    SELECT 'DQ03', 'Negative Monetary Values', 'CRITICAL',
           cnt, 'Rows with notional, market_value, or exposure < 0' FROM dq03_fails
    UNION ALL
    SELECT 'DQ04', 'Orphan Dimension Keys', 'CRITICAL',
           cnt, 'Rows missing product_id or counterparty_id in dimensions' FROM dq04_fails
    UNION ALL
    SELECT 'DQ05', 'Missing Business Days', 'WARNING',
           cnt, 'Weekday gaps inside staging date range' FROM dq05_fails
    UNION ALL
    SELECT 'DQ06', 'Stale or Future Dates', 'WARNING',
           cnt, 'Dates outside [ref_date - lookback_days, ref_date]' FROM dq06_fails
    UNION ALL
    SELECT 'DQ07', 'Exposure Outliers (>3 StdDev or >50% DoD Jump)', 'WARNING',
           cnt, 'Statistical or day-over-day jump anomalies' FROM dq07_fails
    UNION ALL
    SELECT 'DQ08', 'Invalid Currency or Status Codes', 'CRITICAL',
           cnt, 'Unsupported ISO currency or lifecycle status' FROM dq08_fails
    UNION ALL
    SELECT 'DQ09', 'Daily Completeness vs Trailing 5-Day Average', 'WARNING',
           cnt, 'Dates with >20% volume drop vs trailing 5-day avg' FROM dq09_fails
)
INSERT INTO dq_check_results (
    run_id,
    run_timestamp,
    check_id,
    check_name,
    severity,
    status,
    failed_row_count,
    details
)
SELECT
    :run_id,
    :run_timestamp,
    check_id,
    check_name,
    severity,
    CASE WHEN failed_row_count > 0 THEN 'FAIL' ELSE 'PASS' END AS status,
    failed_row_count,
    details || ' (failed=' || failed_row_count || ')'
FROM summary_rows;

-- @name: DQ_ROLLUP_POST_PROMOTE
-- Purpose: Execute DQ10 reconciliation after clean-row promotion and log the
--          PASS/FAIL result into dq_check_results.
WITH stg_agg AS (
    SELECT
        COUNT(*)                     AS stg_rows,
        COALESCE(SUM(exposure), 0.0) AS stg_exposure
    FROM stg_positions
),
fact_agg AS (
    SELECT
        COUNT(*)                     AS fact_rows,
        COALESCE(SUM(exposure), 0.0) AS fact_exposure
    FROM fact_positions
),
reconcile AS (
    SELECT
        stg_agg.stg_rows,
        fact_agg.fact_rows,
        ROUND(stg_agg.stg_exposure, 2)                          AS stg_exposure,
        ROUND(fact_agg.fact_exposure, 2)                        AS fact_exposure,
        ROUND(stg_agg.stg_exposure - fact_agg.fact_exposure, 2) AS variance
    FROM stg_agg
    CROSS JOIN fact_agg
)
INSERT INTO dq_check_results (
    run_id,
    run_timestamp,
    check_id,
    check_name,
    severity,
    status,
    failed_row_count,
    details
)
SELECT
    :run_id,
    :run_timestamp,
    'DQ10',
    'Staging vs Fact Exposure Reconciliation',
    'CRITICAL',
    CASE WHEN ABS(variance) > 0.01 THEN 'FAIL' ELSE 'PASS' END,
    CASE WHEN ABS(variance) > 0.01 THEN 1 ELSE 0 END,
    'stg_exposure=' || stg_exposure || ', fact_exposure=' || fact_exposure ||
    ', variance=' || variance || ', quarantined_rows=' || (stg_rows - fact_rows)
FROM reconcile;

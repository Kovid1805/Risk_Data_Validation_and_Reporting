-- =============================================================================
-- File: 03_dq_checks.sql
-- Purpose: Data Quality (DQ) validation suite (DQ01-DQ11) for risk/position
--          staging data and post-promotion reconciliation bridge, plus roll-up
--          audit logging into dq_check_results.
-- Notes:
--   - Each check DQ01..DQ11 is a standalone named query returning offending rows.
--   - Zero rows returned = PASS; one or more rows returned = FAIL.
--   - DQ01..DQ09 and DQ11 inspect stg_positions before promotion.
--   - DQ10 reconciles stg_positions = fact_positions + quarantine_positions.
-- =============================================================================

-- @name: DQ01
-- @severity: CRITICAL
-- @stage: pre_promote
-- @check_name: Null Check on Critical Columns
-- Purpose: Flag any staging row missing position_id, as_of_date, product_id,
--          counterparty_id, or exposure (NULL or blank string).
SELECT
    s.rowid AS staging_rowid,
    s.load_id,
    s.source_row_number,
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
-- Purpose: Identify all copies of duplicate (position_id, as_of_date) keys,
--          showing copy_count and whether copies conflict on exposure/attrs.
WITH duplicate_keys AS (
    SELECT
        position_id,
        as_of_date,
        COUNT(*) AS copy_count,
        CASE
            WHEN COUNT(DISTINCT COALESCE(exposure, -999999999.0)) > 1
              OR COUNT(DISTINCT COALESCE(product_id, '')) > 1
              OR COUNT(DISTINCT COALESCE(counterparty_id, '')) > 1
              OR COUNT(DISTINCT COALESCE(currency, '')) > 1
            THEN 'CONFLICTING_DUPLICATE'
            ELSE 'EXACT_DUPLICATE'
        END AS duplicate_type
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
    d.copy_count,
    d.duplicate_type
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
--          in-window as_of_date in staging using a recursive calendar CTE.
-- PostgreSQL note: Replace recursive CTE + STRFTIME('%w', ...) with
--                  GENERATE_SERIES(min_dt, max_dt, '1 day') and EXTRACT(DOW FROM d).
WITH RECURSIVE cfg AS (
    SELECT
        COALESCE((SELECT as_of_date FROM pipeline_config WHERE config_id = 1), DATE('now')) AS ref_date,
        COALESCE((SELECT lookback_days FROM pipeline_config WHERE config_id = 1), 120)     AS lookback_days
),
in_window_dates AS (
    SELECT DISTINCT s.as_of_date
    FROM stg_positions AS s
    CROSS JOIN cfg
    WHERE s.as_of_date IS NOT NULL
      AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
      AND s.as_of_date <= cfg.ref_date
      AND s.as_of_date >= DATE(cfg.ref_date, '-' || cfg.lookback_days || ' days')
),
date_bounds AS (
    SELECT
        MIN(as_of_date) AS min_date,
        MAX(as_of_date) AS max_date
    FROM in_window_dates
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
LEFT JOIN in_window_dates AS p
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
        CAST(
            COALESCE(
                (SELECT threshold_value FROM dq_rules WHERE rule_id = 'DQ06'),
                (SELECT lookback_days FROM pipeline_config WHERE config_id = 1),
                120
            ) AS INTEGER
        ) AS lookback_days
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
WITH cfg_dq07 AS (
    SELECT
        COALESCE((SELECT threshold_value FROM dq_rules WHERE rule_id = 'DQ07'), 3.0) AS sigma_mult
),
valid_exposures AS (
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
        COUNT(*)                                                           AS sample_count,
        AVG(exposure)                                                      AS mean_exposure,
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
)
SELECT
    p.staging_rowid,
    p.position_id,
    p.as_of_date,
    p.product_id,
    ROUND(p.exposure, 2)             AS exposure,
    ROUND(ps.mean_exposure, 2)       AS product_mean_exposure,
    ROUND(p.prev_pos_exposure, 2)    AS prev_position_exposure,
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
        END
    ) AS outlier_reason
FROM position_dod AS p
INNER JOIN product_stats AS ps
    ON ps.product_id = p.product_id
CROSS JOIN cfg_dq07
WHERE (
          ps.sample_count >= 10
          AND ps.variance_exposure > 0.0
          AND (p.exposure - ps.mean_exposure) * (p.exposure - ps.mean_exposure)
              > (cfg_dq07.sigma_mult * cfg_dq07.sigma_mult) * ps.variance_exposure
      )
   OR (
          p.prev_pos_exposure IS NOT NULL
          AND p.prev_pos_exposure > 0.0
          AND (p.exposure - p.prev_pos_exposure) / p.prev_pos_exposure > 0.50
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
        COALESCE((SELECT threshold_value FROM dq_rules WHERE rule_id = 'DQ09'), 20.0) AS max_drop_pct
),
daily_counts AS (
    SELECT
        s.as_of_date,
        COUNT(*) AS row_count
    FROM stg_positions AS s
    CROSS JOIN cfg
    WHERE s.as_of_date IS NOT NULL
      AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
      AND s.as_of_date <= cfg.ref_date
      AND s.as_of_date >= DATE(cfg.ref_date, '-' || cfg.lookback_days || ' days')
    GROUP BY s.as_of_date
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
CROSS JOIN cfg
WHERE prior_day_count >= 1
  AND trailing_5d_avg > 0.0
  AND row_count < (1.0 - cfg.max_drop_pct / 100.0) * trailing_5d_avg
ORDER BY as_of_date;

-- @name: DQ10
-- @severity: CRITICAL
-- @stage: post_promote
-- @check_name: Staging vs Fact + Quarantine Reconciliation Bridge
-- Purpose: Verify staging = promoted + quarantined with unexplained = 0.00
--          on both row counts and native exposure after promotion.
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
quar_agg AS (
    SELECT
        COUNT(*)                     AS quar_rows,
        COALESCE(SUM(exposure), 0.0) AS quar_exposure
    FROM quarantine_positions
),
reconcile AS (
    SELECT
        stg_agg.stg_rows,
        fact_agg.fact_rows,
        quar_agg.quar_rows,
        stg_agg.stg_rows - (fact_agg.fact_rows + quar_agg.quar_rows) AS unexplained_rows,
        ROUND(stg_agg.stg_exposure, 2)                              AS stg_exposure,
        ROUND(fact_agg.fact_exposure, 2)                            AS fact_exposure,
        ROUND(quar_agg.quar_exposure, 2)                            AS quar_exposure,
        ROUND(
            stg_agg.stg_exposure - (fact_agg.fact_exposure + quar_agg.quar_exposure),
            2
        )                                                           AS unexplained_exposure
    FROM stg_agg
    CROSS JOIN fact_agg
    CROSS JOIN quar_agg
)
SELECT
    stg_rows,
    fact_rows,
    quar_rows,
    unexplained_rows,
    stg_exposure,
    fact_exposure,
    quar_exposure,
    unexplained_exposure
FROM reconcile
WHERE unexplained_rows != 0
   OR ABS(unexplained_exposure) > 0.01;

-- @name: DQ11
-- @severity: CRITICAL
-- @stage: pre_promote
-- @check_name: Missing FX Rate for Position Currency
-- Purpose: Flag valid-currency staging rows whose currency differs from
--          pipeline_config.base_currency and has no matching rate in fx_rates.
WITH cfg AS (
    SELECT
        COALESCE((SELECT base_currency FROM pipeline_config WHERE config_id = 1), 'USD') AS base_currency
)
SELECT
    s.rowid AS staging_rowid,
    s.position_id,
    s.as_of_date,
    s.currency AS from_currency,
    cfg.base_currency AS to_currency,
    s.exposure
FROM stg_positions AS s
CROSS JOIN cfg
LEFT JOIN fx_rates AS fx
    ON fx.as_of_date = s.as_of_date
   AND fx.from_currency = s.currency
   AND fx.to_currency = cfg.base_currency
WHERE s.as_of_date IS NOT NULL
  AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
  AND s.currency IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF', 'CAD', 'AUD', 'SGD', 'HKD')
  AND s.currency != cfg.base_currency
  AND fx.rate IS NULL;

-- =============================================================================
-- Roll-up Queries: Insert PASS/FAIL audit records into dq_check_results
-- =============================================================================

-- @name: DQ_ROLLUP_PRE_PROMOTE
-- Purpose: Execute DQ01..DQ09 and DQ11 roll-up counts and insert PASS/FAIL
--          audit rows into dq_check_results before promoting clean records.
WITH RECURSIVE
cfg AS (
    SELECT
        COALESCE((SELECT as_of_date FROM pipeline_config WHERE config_id = 1), DATE('now')) AS ref_date,
        CAST(
            COALESCE(
                (SELECT threshold_value FROM dq_rules WHERE rule_id = 'DQ06'),
                (SELECT lookback_days FROM pipeline_config WHERE config_id = 1),
                120
            ) AS INTEGER
        ) AS lookback_days,
        COALESCE((SELECT threshold_value FROM dq_rules WHERE rule_id = 'DQ07'), 3.0)       AS sigma_mult,
        COALESCE((SELECT threshold_value FROM dq_rules WHERE rule_id = 'DQ09'), 20.0)      AS max_drop_pct,
        COALESCE((SELECT base_currency FROM pipeline_config WHERE config_id = 1), 'USD')   AS base_currency,
        COALESCE((SELECT config_version FROM pipeline_config WHERE config_id = 1), 1)      AS config_version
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
in_window_dates AS (
    SELECT DISTINCT s.as_of_date
    FROM stg_positions AS s
    CROSS JOIN cfg
    WHERE s.as_of_date IS NOT NULL
      AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
      AND s.as_of_date <= cfg.ref_date
      AND s.as_of_date >= DATE(cfg.ref_date, '-' || cfg.lookback_days || ' days')
),
date_bounds AS (
    SELECT MIN(as_of_date) AS min_date, MAX(as_of_date) AS max_date
    FROM in_window_dates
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
dq05_fails AS (
    SELECT COUNT(*) AS cnt
    FROM calendar_dates AS c
    LEFT JOIN in_window_dates AS p ON p.as_of_date = c.cal_date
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
dq07_fails AS (
    SELECT COUNT(*) AS cnt
    FROM position_dod AS p
    INNER JOIN product_stats AS ps ON ps.product_id = p.product_id
    CROSS JOIN cfg
    WHERE (
              ps.sample_count >= 10
              AND ps.variance_exposure > 0.0
              AND (p.exposure - ps.mean_exposure) * (p.exposure - ps.mean_exposure)
                  > (cfg.sigma_mult * cfg.sigma_mult) * ps.variance_exposure
          )
       OR (
              p.prev_pos_exposure IS NOT NULL
              AND p.prev_pos_exposure > 0.0
              AND (p.exposure - p.prev_pos_exposure) / p.prev_pos_exposure > 0.50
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
    SELECT
        s.as_of_date,
        COUNT(*) AS row_count
    FROM stg_positions AS s
    CROSS JOIN cfg
    WHERE s.as_of_date IS NOT NULL
      AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
      AND s.as_of_date <= cfg.ref_date
      AND s.as_of_date >= DATE(cfg.ref_date, '-' || cfg.lookback_days || ' days')
    GROUP BY s.as_of_date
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
    CROSS JOIN cfg
    WHERE prior_day_count >= 1
      AND trailing_5d_avg > 0.0
      AND row_count < (1.0 - cfg.max_drop_pct / 100.0) * trailing_5d_avg
),
dq11_fails AS (
    SELECT COUNT(*) AS cnt
    FROM stg_positions AS s
    CROSS JOIN cfg
    LEFT JOIN fx_rates AS fx
        ON fx.as_of_date = s.as_of_date
       AND fx.from_currency = s.currency
       AND fx.to_currency = cfg.base_currency
    WHERE s.as_of_date IS NOT NULL
      AND s.as_of_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
      AND s.currency IN ('USD', 'EUR', 'GBP', 'JPY', 'CHF', 'CAD', 'AUD', 'SGD', 'HKD')
      AND s.currency != cfg.base_currency
      AND fx.rate IS NULL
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
    UNION ALL
    SELECT 'DQ11', 'Missing FX Rate for Position Currency', 'CRITICAL',
           cnt, 'Non-base currency positions missing daily fx_rates entry' FROM dq11_fails
)
INSERT INTO dq_check_results (
    run_id,
    run_timestamp,
    check_id,
    check_name,
    severity,
    status,
    failed_row_count,
    details,
    config_version
)
SELECT
    :run_id,
    :run_timestamp,
    s.check_id,
    COALESCE(r.rule_name, s.check_name),
    COALESCE(r.severity, s.severity),
    CASE
        WHEN COALESCE(r.enabled, 1) = 0 THEN 'PASS'
        WHEN s.failed_row_count > 0 THEN 'FAIL'
        ELSE 'PASS'
    END AS status,
    CASE
        WHEN COALESCE(r.enabled, 1) = 0 THEN 0
        ELSE s.failed_row_count
    END AS failed_row_count,
    CASE
        WHEN COALESCE(r.enabled, 1) = 0 THEN 'Rule disabled in dq_rules'
        ELSE s.details || ' (failed=' || s.failed_row_count || ')'
    END AS details,
    cfg.config_version
FROM summary_rows AS s
CROSS JOIN cfg
LEFT JOIN dq_rules AS r
    ON r.rule_id = s.check_id;

-- @name: DQ_ROLLUP_POST_PROMOTE
-- Purpose: Execute DQ10 reconciliation bridge check after promotion/quarantine
--          routing and log PASS/FAIL result into dq_check_results.
WITH cfg AS (
    SELECT COALESCE((SELECT config_version FROM pipeline_config WHERE config_id = 1), 1) AS config_version
),
rule_meta AS (
    SELECT
        COALESCE((SELECT enabled FROM dq_rules WHERE rule_id = 'DQ10'), 1) AS enabled,
        COALESCE((SELECT severity FROM dq_rules WHERE rule_id = 'DQ10'), 'CRITICAL') AS severity
),
stg_agg AS (
    SELECT
        COUNT(*)                     AS stg_rows,
        COALESCE(SUM(exposure), 0.0) AS stg_exposure
    FROM stg_positions
),
fact_agg AS (
    SELECT
        COUNT(*)                          AS fact_rows,
        COALESCE(SUM(exposure), 0.0)      AS fact_native_exposure,
        COALESCE(SUM(exposure_base), 0.0) AS fact_base_exposure
    FROM fact_positions
),
quar_agg AS (
    SELECT
        COUNT(*)                     AS quar_rows,
        COALESCE(SUM(exposure), 0.0) AS quar_native_exposure
    FROM quarantine_positions
),
reconcile AS (
    SELECT
        stg_agg.stg_rows,
        fact_agg.fact_rows,
        quar_agg.quar_rows,
        stg_agg.stg_rows - (fact_agg.fact_rows + quar_agg.quar_rows) AS unexplained_rows,
        ROUND(stg_agg.stg_exposure, 2)                              AS stg_exposure,
        ROUND(fact_agg.fact_native_exposure, 2)                     AS fact_native_exposure,
        ROUND(fact_agg.fact_base_exposure, 2)                       AS fact_base_exposure,
        ROUND(quar_agg.quar_native_exposure, 2)                     AS quar_native_exposure,
        ROUND(
            stg_agg.stg_exposure - (fact_agg.fact_native_exposure + quar_agg.quar_native_exposure),
            2
        )                                                           AS unexplained_exposure
    FROM stg_agg
    CROSS JOIN fact_agg
    CROSS JOIN quar_agg
)
INSERT INTO dq_check_results (
    run_id,
    run_timestamp,
    check_id,
    check_name,
    severity,
    status,
    failed_row_count,
    details,
    config_version
)
SELECT
    :run_id,
    :run_timestamp,
    'DQ10',
    'Staging vs Fact + Quarantine Reconciliation Bridge',
    rule_meta.severity,
    CASE
        WHEN rule_meta.enabled = 0 THEN 'PASS'
        WHEN unexplained_rows != 0 OR ABS(unexplained_exposure) > 0.01 THEN 'FAIL'
        ELSE 'PASS'
    END,
    CASE
        WHEN rule_meta.enabled = 0 THEN 0
        WHEN unexplained_rows != 0 OR ABS(unexplained_exposure) > 0.01 THEN 1
        ELSE 0
    END,
    CASE
        WHEN rule_meta.enabled = 0 THEN 'Rule disabled in dq_rules'
        ELSE 'stg=' || stg_exposure || ', promoted_native=' || fact_native_exposure ||
             ', quarantined_native=' || quar_native_exposure || ', unexplained=' || unexplained_exposure ||
             ', promoted_base=' || fact_base_exposure
    END,
    cfg.config_version
FROM reconcile
CROSS JOIN cfg
CROSS JOIN rule_meta;

-- =============================================================================
-- Exception Lifecycle & Draft Publication Initialization
-- =============================================================================

-- @name: SYNC_EXCEPTIONS_OPEN
-- Purpose: Open exceptions for any FAIL check in :run_id that does not already
--          have an active OPEN, ACKNOWLEDGED, or non-expired WAIVED exception.
INSERT INTO exceptions (
    exception_id,
    run_id,
    check_id,
    as_of_date,
    status,
    owner,
    comment,
    waiver_reason,
    waiver_expiry,
    created_at,
    updated_at
)
SELECT
    'EXC-' || d.check_id || '-' || SUBSTR(d.run_id, 5, 18),
    d.run_id,
    d.check_id,
    COALESCE((SELECT MAX(as_of_date) FROM fact_positions), DATE('now')),
    'OPEN',
    NULL,
    'Auto-opened by pipeline run ' || d.run_id || ' (' || d.failed_row_count || ' failed rows)',
    NULL,
    NULL,
    :run_timestamp,
    :run_timestamp
FROM dq_check_results AS d
WHERE d.run_id = :run_id
  AND d.status = 'FAIL'
  AND NOT EXISTS (
      SELECT 1
      FROM exceptions AS e
      WHERE e.check_id = d.check_id
        AND (
            e.status IN ('OPEN', 'ACKNOWLEDGED')
            OR (
                e.status = 'WAIVED'
                AND (e.waiver_expiry IS NULL OR e.waiver_expiry >= DATE('now'))
            )
        )
  );

-- @name: SYNC_EXCEPTIONS_HISTORY
-- Purpose: Write initial OPEN audit history entry for newly created exceptions.
INSERT INTO exception_history (
    exception_id,
    previous_status,
    new_status,
    changed_by,
    comment,
    waiver_reason,
    waiver_expiry,
    changed_at
)
SELECT
    e.exception_id,
    NULL,
    'OPEN',
    'pipeline_runner',
    e.comment,
    NULL,
    NULL,
    :run_timestamp
FROM exceptions AS e
WHERE e.run_id = :run_id
  AND NOT EXISTS (
      SELECT 1 FROM exception_history AS eh WHERE eh.exception_id = e.exception_id
  );

-- @name: INIT_DRAFT_PUBLICATION
-- Purpose: Create initial DRAFT publication gate record for :run_id.
INSERT INTO report_publications (
    publication_id,
    run_id,
    as_of_date,
    publish_status,
    critical_fail_count,
    waived_critical_count,
    approved_by,
    approval_reason,
    config_version,
    published_at
)
SELECT
    'PUB-' || SUBSTR(:run_id, 5),
    :run_id,
    COALESCE((SELECT MAX(as_of_date) FROM fact_positions), DATE('now')),
    'DRAFT',
    COALESCE(SUM(CASE WHEN status = 'FAIL' AND severity = 'CRITICAL' THEN 1 ELSE 0 END), 0),
    COALESCE(SUM(
        CASE
            WHEN status = 'FAIL' AND severity = 'CRITICAL' AND EXISTS (
                SELECT 1 FROM exceptions AS e
                WHERE e.check_id = dq_check_results.check_id
                  AND e.status = 'WAIVED'
                  AND (e.waiver_expiry IS NULL OR e.waiver_expiry >= DATE('now'))
            )
            THEN 1 ELSE 0
        END
    ), 0),
    NULL,
    NULL,
    COALESCE((SELECT config_version FROM pipeline_config WHERE config_id = 1), 1),
    NULL
FROM dq_check_results
WHERE run_id = :run_id;

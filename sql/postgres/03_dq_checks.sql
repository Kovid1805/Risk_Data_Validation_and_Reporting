-- =============================================================================
-- File: sql/postgres/03_dq_checks.sql
-- Purpose: PostgreSQL-native DQ checks (using STDDEV_POP, GENERATE_SERIES, EXTRACT)
-- =============================================================================

-- DQ05: Missing Business Days using GENERATE_SERIES + EXTRACT(DOW)
WITH cfg AS (
    SELECT as_of_date AS ref_date, lookback_days FROM pipeline_config WHERE config_id = 1
),
in_window_dates AS (
    SELECT DISTINCT s.as_of_date::DATE AS dt
    FROM stg_positions AS s
    CROSS JOIN cfg
    WHERE s.as_of_date ~ '^\d{4}-\d{2}-\d{2}$'
      AND s.as_of_date::DATE BETWEEN (cfg.ref_date - (cfg.lookback_days || ' days')::INTERVAL)::DATE AND cfg.ref_date
),
bounds AS (
    SELECT MIN(dt) AS min_dt, MAX(dt) AS max_dt FROM in_window_dates
),
cal AS (
    SELECT gs::DATE AS cal_date
    FROM bounds, GENERATE_SERIES(bounds.min_dt, bounds.max_dt, INTERVAL '1 day') AS gs
    WHERE bounds.min_dt IS NOT NULL
)
SELECT cal.cal_date AS missing_business_date, TO_CHAR(cal.cal_date, 'Day') AS day_of_week
FROM cal
LEFT JOIN in_window_dates p ON p.dt = cal.cal_date
WHERE EXTRACT(DOW FROM cal.cal_date) NOT IN (0, 6)
  AND p.dt IS NULL
ORDER BY cal.cal_date;

-- DQ07: Exposure Outliers using native PostgreSQL STDDEV_POP()
WITH stats AS (
    SELECT
        product_id,
        COUNT(*) AS sample_count,
        AVG(exposure) AS mean_exposure,
        STDDEV_POP(exposure) AS std_exposure
    FROM stg_positions
    WHERE exposure IS NOT NULL AND exposure >= 0
    GROUP BY product_id
),
pos_dod AS (
    SELECT
        staging_id,
        position_id,
        as_of_date,
        product_id,
        exposure,
        LAG(exposure) OVER (PARTITION BY position_id ORDER BY as_of_date, staging_id) AS prev_pos_exposure
    FROM stg_positions
    WHERE position_id IS NOT NULL AND as_of_date ~ '^\d{4}-\d{2}-\d{2}$' AND exposure >= 0
)
SELECT
    p.staging_id,
    p.position_id,
    p.as_of_date,
    p.product_id,
    p.exposure
FROM pos_dod AS p
INNER JOIN stats AS s ON s.product_id = p.product_id
WHERE (s.sample_count >= 10 AND s.std_exposure > 0 AND ABS(p.exposure - s.mean_exposure) > 3.0 * s.std_exposure)
   OR (p.prev_pos_exposure > 0 AND (p.exposure - p.prev_pos_exposure) / p.prev_pos_exposure > 0.50);

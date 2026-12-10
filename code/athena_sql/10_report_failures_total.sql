-- Report facts 1 of 4: headline numbers for one quarter.
-- drive_report.py fills ${YEAR}, ${MONTH_FROM} and ${MONTH_TO}, e.g. 2025, 1, 3 for 2025Q1.
-- failures is also the number of drives that failed, because failure = 1 only on a drive's last day.
-- avg_drives_per_day is drive_days / days, so the large serial_number column is never read.
-- afr_pct is the annualised failure rate: failures / (drive_days / 365) x 100.
SELECT COUNT(*)                                                       AS drive_days,
       COUNT(DISTINCT "date")                                         AS days,
       CAST(ROUND(COUNT(*) * 1.0 / COUNT(DISTINCT "date")) AS BIGINT) AS avg_drives_per_day,
       SUM(failure)                                                   AS failures,
       ROUND(SUM(failure) * 365.0 * 100 / COUNT(*), 2)                AS afr_pct
FROM   db_smart_logs.drivestats
WHERE  year = ${YEAR} AND month BETWEEN ${MONTH_FROM} AND ${MONTH_TO};

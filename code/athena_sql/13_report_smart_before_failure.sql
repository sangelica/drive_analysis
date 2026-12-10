-- Report facts 4 of 4: how often five warning-sign SMART attributes are non-zero on the day a
-- drive failed, compared with all other drive-days in the quarter.
-- drive_report.py fills ${YEAR}, ${MONTH_FROM} and ${MONTH_TO}.
-- A share of non-zero values is used rather than an average, because a few drives with huge
-- raw counts would dominate an average. COUNT(column) skips NULLs, so drives that don't
-- report an attribute are left out of its share.
-- NOTE: drive type, drive days, percentage count of non-zero values for 5 attributes, GROUPED by 1 (drive_day_type)
SELECT CASE WHEN failure = 1 THEN 'failure day' ELSE 'other days' END              AS drive_day_type,
       COUNT(*)                                                                    AS drive_days,
       ROUND(100.0 * COUNT_IF(smart_5_raw > 0)   / COUNT(smart_5_raw), 2)          AS pct_smart_5_raw_nonzero,
       ROUND(100.0 * COUNT_IF(smart_187_raw > 0) / COUNT(smart_187_raw), 2)        AS pct_smart_187_raw_nonzero,
       ROUND(100.0 * COUNT_IF(smart_188_raw > 0) / COUNT(smart_188_raw), 2)        AS pct_smart_188_raw_nonzero,
       ROUND(100.0 * COUNT_IF(smart_197_raw > 0) / COUNT(smart_197_raw), 2)        AS pct_smart_197_raw_nonzero,
       ROUND(100.0 * COUNT_IF(smart_198_raw > 0) / COUNT(smart_198_raw), 2)        AS pct_smart_198_raw_nonzero
FROM   db_smart_logs.drivestats
WHERE  year = ${YEAR} AND month BETWEEN ${MONTH_FROM} AND ${MONTH_TO}
GROUP  BY 1
ORDER  BY 1;

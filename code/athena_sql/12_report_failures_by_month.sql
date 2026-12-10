-- Report facts 3 of 4: failures in each month of one quarter, to show the trend.
-- drive_report.py fills ${YEAR}, ${MONTH_FROM} and ${MONTH_TO}.
SELECT month,
       COUNT(*)                                         AS drive_days,
       SUM(failure)                                     AS failures,
       ROUND(SUM(failure) * 365.0 * 100 / COUNT(*), 2)  AS afr_pct
FROM   db_smart_logs.drivestats
WHERE  year = ${YEAR} AND month BETWEEN ${MONTH_FROM} AND ${MONTH_TO}
GROUP  BY month
ORDER  BY month;

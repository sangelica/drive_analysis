-- Report facts 2 of 4: the 20 drive models with the highest annualised failure rate in one quarter.
-- drive_report.py fills ${YEAR}, ${MONTH_FROM}, ${MONTH_TO} and ${MIN_DRIVE_DAYS}.
-- Models with fewer than ${MIN_DRIVE_DAYS} drive-days are left out, because one failure
-- among a handful of drives would otherwise put a rare model at the top.
SELECT model,
       COUNT(*)                                         AS drive_days,
       SUM(failure)                                     AS failures,
       ROUND(SUM(failure) * 365.0 * 100 / COUNT(*), 2)  AS afr_pct
FROM   db_smart_logs.drivestats
WHERE  year = ${YEAR} AND month BETWEEN ${MONTH_FROM} AND ${MONTH_TO}
GROUP  BY model
HAVING COUNT(*) >= ${MIN_DRIVE_DAYS}
ORDER  BY afr_pct DESC, failures DESC
LIMIT  20;

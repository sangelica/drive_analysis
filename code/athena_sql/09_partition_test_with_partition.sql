-- Partition experiment, query B: same as 08, plus the partition columns year and month,
-- so Athena reads only the year=2025/month=01/ folder.
SELECT model, COUNT(*) AS drive_days, SUM(failure) AS failures
FROM   db_smart_logs.drivestats
WHERE  year = 2025 AND month = 1
  AND  "date" BETWEEN DATE '2025-01-01' AND DATE '2025-01-31'
GROUP  BY model
ORDER  BY failures DESC;

-- Partition experiment, query A: filters on the date column only, no partition columns.
-- Returns the same rows as 09. Compare planning time, run time and data scanned between the two.
SELECT model, COUNT(*) AS drive_days, SUM(failure) AS failures
FROM   db_smart_logs.drivestats
WHERE  "date" BETWEEN DATE '2025-01-01' AND DATE '2025-01-31'
GROUP  BY model
ORDER  BY failures DESC;

SELECT "date", model, serial_number,
       COUNT(*)     AS drive_log_per_date,
       SUM(failure) AS failures
FROM   curated_temp
WHERE failure = 1
GROUP  BY "date", model, serial_number
ORDER  BY "date", model, serial_number;
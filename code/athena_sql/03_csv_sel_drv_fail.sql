SELECT "date", model, serial_number,
       COUNT(*)     AS drive_log_per_date,
       SUM(failure) AS failures
FROM   smart_log
WHERE failure = 1
GROUP  BY "date", model, serial_number
ORDER  BY "date", model, serial_number;
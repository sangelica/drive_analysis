-- Expected output: 0 rows. Any row returned is a day where the two tables disagree.
-- Run it once more with the two halves swapped to check the other direction.
SELECT "date", model, serial_number, COUNT(*), SUM(failure)
FROM curated_temp WHERE failure = 1 GROUP BY 1, 2, 3
EXCEPT
SELECT "date", model, serial_number, COUNT(*), SUM(failure)
FROM smart_log WHERE failure = 1 GROUP BY 1, 2, 3;


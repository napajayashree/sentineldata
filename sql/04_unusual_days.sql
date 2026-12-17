-- Days whose volume is far from the average of the same weekday over the four weeks before.
WITH daily AS (
    SELECT dt, sum(trips) AS trips FROM daily_revenue GROUP BY dt
), compared AS (
    SELECT a.dt, a.trips, avg(b.trips) AS usual
    FROM daily a JOIN daily b
      ON date_diff('day', CAST(b.dt AS date), CAST(a.dt AS date)) IN (7, 14, 21, 28)
    GROUP BY a.dt, a.trips
    HAVING count(*) >= 3
)
SELECT dt, trips, CAST(round(usual) AS bigint) AS usual_trips, round(1e2 * (trips / usual - 1), 1) AS pct_change
FROM compared
WHERE abs(trips / usual - 1) > 0.35
ORDER BY abs(trips / usual - 1) DESC

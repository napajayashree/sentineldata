-- Net revenue, trips and average fare per day, with the change against the same weekday a week before.
-- Doubles (1e2), not decimals: Athena would round a decimal division to one place.
WITH daily AS (
    SELECT dt, sum(trips) AS trips, sum(revenue_cents) / 1e2 AS revenue
    FROM daily_revenue
    WHERE dt BETWEEN '2021-02-25' AND '2021-03-31'
    GROUP BY dt
)
SELECT dt, trips, round(revenue, 2) AS revenue_usd, round(revenue / trips, 2) AS usd_per_trip,
       round(1e2 * (revenue / lag(revenue, 7) OVER (ORDER BY dt) - 1), 1) AS pct_vs_last_week
FROM daily
ORDER BY dt DESC
LIMIT 7

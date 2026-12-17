-- How people pay, by month. Payment type 0 marks records without one.
SELECT substr(dt, 1, 7) AS month,
       CASE payment_type WHEN 1 THEN 'card' WHEN 2 THEN 'cash' WHEN 3 THEN 'no charge' WHEN 4 THEN 'dispute' ELSE 'unknown' END AS paid_by,
       sum(trips) AS trips,
       round(1e2 * sum(trips) / sum(sum(trips)) OVER (PARTITION BY substr(dt, 1, 7)), 1) AS pct_of_trips,
       round(1e2 * sum(tip_cents) / nullif(sum(fare_cents), 0), 1) AS tip_pct_of_fare
FROM daily_revenue
GROUP BY substr(dt, 1, 7), payment_type
ORDER BY month, trips DESC

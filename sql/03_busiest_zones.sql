-- The ten busiest pickup zones in the evening rush and their share of all evening trips.
SELECT zone_id, sum(trips) AS evening_trips,
       round(1e2 * sum(trips) / sum(sum(trips)) OVER (), 2) AS pct_of_evening
FROM zone_demand
WHERE hour BETWEEN 16 AND 19
GROUP BY zone_id
ORDER BY evening_trips DESC
LIMIT 10

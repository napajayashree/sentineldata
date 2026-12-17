# Query results

Produced by `python scripts/run_sql.py` from the tables the local replay built.

## 01_daily_revenue.sql

Net revenue, trips and average fare per day, with the change against the same weekday a week before. Doubles (1e2), not decimals: Athena would round a decimal division to one place.

| dt | trips | revenue_usd | usd_per_trip | pct_vs_last_week |
| --- | --- | --- | --- | --- |
| 2021-03-31 | 67302 | 1204006.32 | 17.89 | 0.6 |
| 2021-03-30 | 66516 | 1200039.11 | 18.04 | 7.3 |
| 2021-03-29 | 57978 | 1044071.2 | 18.01 | -3.0 |
| 2021-03-28 | 40313 | 746589.8 | 18.52 | -10.6 |
| 2021-03-27 | 67276 | 1197774.89 | 17.8 | 12.1 |
| 2021-03-26 | 73402 | 1337642.11 | 18.22 | 2.8 |
| 2021-03-25 | 69662 | 1244887.97 | 17.87 | -0.7 |

## 02_payment_mix.sql

How people pay, by month. Payment type 0 marks records without one.

| month | paid_by | trips | pct_of_trips | tip_pct_of_fare |
| --- | --- | --- | --- | --- |
| 2021-01 | card | 934454 | 68.5 | 23.8 |
| 2021-01 | cash | 322874 | 23.7 | 0.0 |
| 2021-01 | unknown | 92674 | 6.8 | 6.7 |
| 2021-01 | no charge | 8384 | 0.6 | -0.5 |
| 2021-01 | dispute | 5666 | 0.4 | -1.3 |
| 2021-02 | card | 949859 | 69.6 | 23.8 |
| 2021-02 | cash | 309423 | 22.7 | 0.0 |
| 2021-02 | unknown | 91867 | 6.7 | 3.7 |
| 2021-02 | no charge | 8679 | 0.6 | -0.3 |
| 2021-02 | dispute | 5460 | 0.4 | 0.4 |
| 2021-03 | card | 1345950 | 70.2 | 23.9 |
| 2021-03 | cash | 431875 | 22.5 | 0.0 |
| 2021-03 | unknown | 121440 | 6.3 | 3.9 |
| 2021-03 | no charge | 11811 | 0.6 | -0.0 |
| 2021-03 | dispute | 7552 | 0.4 | -0.3 |

## 03_busiest_zones.sql

The ten busiest pickup zones in the evening rush and their share of all evening trips.

| zone_id | evening_trips | pct_of_evening |
| --- | --- | --- |
| 237 | 70431 | 5.41 |
| 161 | 62180 | 4.77 |
| 236 | 62072 | 4.77 |
| 162 | 49044 | 3.77 |
| 170 | 44465 | 3.41 |
| 142 | 42112 | 3.23 |
| 141 | 40454 | 3.11 |
| 140 | 40223 | 3.09 |
| 239 | 39988 | 3.07 |
| 234 | 39232 | 3.01 |

## 04_unusual_days.sql

Days whose volume is far from the average of the same weekday over the four weeks before.

| dt | trips | usual_trips | pct_change |
| --- | --- | --- | --- |
| 2021-02-01 | 6667 | 43799 | -84.8 |
| 2021-02-08 | 51431 | 34380 | 49.6 |
| 2021-03-01 | 54604 | 37195 | 46.8 |
| 2021-02-02 | 28904 | 48806 | -40.8 |
| 2021-02-22 | 50520 | 36372 | 38.9 |

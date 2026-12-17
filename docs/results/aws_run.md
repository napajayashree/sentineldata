Run on AWS in us-east-1 on 2026-12-17.

| Delivery | Rows | Result | Workflow | Upload to finish |
| --- | --- | --- | --- | --- |
| Good batch, 00-06 | 1,605 | published | 72.4 s | 75.2 s |
| Good batch, 06-12 | 18,674 | published | 1.8 s | 3.3 s |
| Good batch, 18-24 | 15,873 | published | 1.5 s | 3.2 s |
| Same batch again, new name and row order | 18,674 | duplicate | 5.4 s | 7.3 s |
| Amounts x 100 | 28,483 | quarantined | 7.6 s | 9.4 s |
| Corrected file | 28,483 | published | 1.8 s | 3.3 s |

- Passed: every delivery ended as expected
- Passed: API: wrong unit diagnosed, incident resolved
- Passed: API: duplicate recognized, incident resolved
- Passed: Athena totals equal the reference

Athena: 64,353 trips, $1,131,611.97

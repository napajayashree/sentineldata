# SentinelData

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)

**When a revenue dashboard drops 40% overnight, is the business in trouble or is the data broken?**

SentinelData sits between incoming files and the tables people rely on. It checks every batch, holds back the bad ones, names the likely cause and the affected dashboards, and replays the corrected file with proof that the numbers add up again. It has been deployed and tested on AWS (S3, SQS, Lambda, Step Functions, DynamoDB, Athena) and also runs on a laptop without an AWS account.

![Dashboard](docs/images/dashboard_overview.png)

## Results

Measured on 4.67 million real NYC taxi trips from January to March 2021. The models were trained on January only. `docs/results` holds the raw output.

| | Target | Measured |
| --- | --- | --- |
| Trips processed end to end | 1 to 5 million | **4,865,742** delivered, including repeats and bad files |
| Downstream days equal to an independent SQL calculation | all | **90 of 90**, to the cent |
| Failure scenarios handled end to end | 8 to 10 | **14 of 14** |
| Damaged batches detected (recall) | above 90% | **87.1%** (460 of 528) |
| Precision | above 90% | **97.3%** |
| False alarms on untouched batches | | **5.5%** (13 of 236) |
| Right cause ranked first, among detected batches | | **97.8%** |
| Bad file held and incident opened, on AWS | under 60 s | **9.4 s** |
| Corrected file published and verified, on AWS | under 5 min | **3.3 s** |
| First batch after a fresh deployment, on AWS | | 75 s (cold start) |
| Estimated AWS cost of the whole three-month replay | $10 to $30 | **about $0.45** |

> **What ran where.** The three-month replay, the 14 scenarios and the detection scores come from a local emulation of AWS ([Moto](https://github.com/getmoto/moto)). The live AWS test covers one day: 64,353 published trips in six deliveries. The cost is calculated from counted calls and list prices, not taken from a bill.

### Live test on AWS

Run on December 17, 2026 in `us-east-1` by `scripts/deploy.sh`. The stack was removed afterwards to avoid cost, and one command brings it back:

| Delivery | Rows | Result | Workflow | Upload to finish |
| --- | --- | --- | --- | --- |
| Good batch, 00-06 | 1,605 | published | 72.4 s | 75.2 s |
| Good batch, 06-12 | 18,674 | published | 1.8 s | 3.3 s |
| Good batch, 18-24 | 15,873 | published | 1.5 s | 3.2 s |
| Same batch again, new name and row order | 18,674 | duplicate | 5.4 s | 7.3 s |
| Amounts x 100 | 28,483 | quarantined | 7.6 s | 9.4 s |
| Corrected file | 28,483 | published | 1.8 s | 3.3 s |

The API reported both incidents as resolved, and Athena returned 64,353 trips and $1,131,611.97, equal to the reference computed from the original files. The first batch is slow because AWS starts every function for the first time.

**The damaged file on its way through Step Functions.** Green is the path it took: validated, flagged, quarantined, investigated, alert sent. It never reached Publish.

![Step Functions run of the damaged file](docs/images/aws_step_functions.png)

**The same day queried in Athena afterwards.** The duplicate and the damaged file left no trace in the total.

```sql
SELECT dt, sum(trips) AS trips, sum(revenue_cents) / 1e2 AS revenue_usd
FROM daily_revenue
WHERE dt = '2021-03-10'
GROUP BY dt
```

![Athena result](docs/images/aws_athena.png)

<details><summary><b>The data lake in S3</b></summary>

![S3 folders](docs/images/aws_s3.png)

</details>

### Each layer catches what the one before cannot

![Detection by layer](docs/images/detection_matrix.png)

Rules alone find 59% of the damage, statistics raise it to 83%, and the Isolation Forest adds the one case neither can see: **amounts attached to the wrong trips**, where every column still looks normal by itself.

Recall falls short of the 90% target because of the subtle settings: an 8% currency error, or 30% of the amounts misplaced. And when the forest does fire, it usually only warns: the batch is published with an open incident, not blocked.

### It also found things nobody planted

- **A date-format bug in the public data.** In records without a vendor, the minute of the timestamp is often the month number. It explains 18,427 trips that end before they start.
- **The blizzard of February 1, 2021** and the **hour skipped by daylight saving** on March 14.

The evidence is in [docs/FINDINGS.md](docs/FINDINGS.md).

![Real events](docs/images/real_events.png)

## An incident, start to finish

Amounts in the morning batch of March 2 were multiplied by 1.35, as a double currency conversion would do. Totals still added up, so every rule passed. The statistics did not.

![Incident](docs/images/dashboard_incident.png)

The batch was held, the tables kept their last good state, finance's dashboard and report were listed as waiting, and the corrected file was replayed and verified.

## How it works

```mermaid
flowchart TB
    P[Producer uploads Parquet] --> RAW[(S3 raw)] --> Q[SQS queue] --> ING[Lambda: ingest]
    Q -.->|after 3 failures| DLQ[Dead-letter queue]
    ING --> V
    subgraph SFN[Step Functions workflow]
        V[Validate] --> D[Detect anomalies] --> C{Safe?}
        C -->|yes| PUB[Publish] --> RB[Rebuild tables and verify] --> CL[Close incidents]
        C -->|no| QU[Quarantine] --> INV[Investigate and alert]
    end
    RB --> M[(S3 marts)] --> ATH[Athena]
    CL --> DDB[(DynamoDB: state and incidents)]
    INV --> DDB
    DDB --> API[API Gateway + Lambda] --> UI[Streamlit dashboard]
```

A scheduled freshness check (EventBridge) reports batches that never arrive, SNS sends the alerts, and an approver can release or recall a batch through the API.

| Question | Answer |
| --- | --- |
| What if an event or a file arrives twice? | Claims, a content hash and whole-day rebuilds make it harmless. |
| Who is affected? | Column-level lineage. Missing passenger counts are not reported to finance. |
| What does it do without asking? | Ignore duplicates, retry, replay corrected files that pass. Overrides need a named person and a reason. |
| Does AI decide anything? | No. Causes come from inspectable rules. A Bedrock model can phrase them, must cite evidence and is off by default. |

The reasoning and the known limits are in [docs/DESIGN.md](docs/DESIGN.md).

## Run it

Python 3.13. No AWS account needed.

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt -e .

python scripts/run_scenarios.py      # 14 failures on one day of real data, about 30 seconds
streamlit run dashboard/app.py       # the recorded three-month run
pytest                               # about a minute
```

<details><summary><b>Output of the scenario run</b></summary>

```text
PASS  duplicate_upload  (1.15 s)
      ok  copy recognized despite new name and row order
      ok  closed without a person
      ok  revenue not counted twice
      ok  tables equal the reference
PASS  repeated_event  (1.04 s)
      ok  five notifications, one workflow
      ok  tables equal the reference
PASS  missing_column  (1.15 s)
      ok  bad batch quarantined
      ok  downstream tables untouched
      ok  cause named: schema_change
      ok  corrected file published
      ok  incident closed with verification
      ok  tables equal the reference
PASS  missing_values  (1.14 s)
      ok  bad batch quarantined
      ok  downstream tables untouched
      ok  cause named: missing_values
      ok  corrected file published
      ok  incident closed with verification
      ok  tables equal the reference
PASS  fares_in_cents  (1.18 s)
      ok  bad batch quarantined
      ok  downstream tables untouched
      ok  cause named: unit_error
      ok  corrected file published
      ok  incident closed with verification
      ok  tables equal the reference
PASS  wrong_currency  (1.26 s)
      ok  bad batch quarantined
      ok  downstream tables untouched
      ok  cause named: currency_error
      ok  corrected file published
      ok  incident closed with verification
      ok  tables equal the reference
PASS  truncated_file  (1.13 s)
      ok  bad batch quarantined
      ok  downstream tables untouched
      ok  cause named: truncated_delivery
      ok  corrected file published
      ok  incident closed with verification
      ok  tables equal the reference
PASS  late_batch  (1.12 s)
      ok  no alert inside the agreed delay
      ok  alert after the agreed delay
      ok  alerted once only
      ok  incident closed on arrival
      ok  tables equal the reference
PASS  brief_outage  (0.97 s)
      ok  four failed calls retried
      ok  workflow still succeeded
      ok  tables equal the reference
PASS  lasting_outage  (1.17 s)
      ok  workflow failed after 3 retries
      ok  incident opened
      ok  second delivery published
      ok  tables equal the reference
PASS  poison_message  (0.91 s)
      ok  bad message in the dead-letter queue
      ok  good message unaffected
      ok  tables equal the reference
PASS  input_drift  (0.98 s)
      ok  published with a warning
      ok  models listed as affected
      ok  revenue not listed as affected
PASS  bad_batch_got_through  (1.64 s)
      ok  error missed by detection (known limit)
      ok  tables are wrong while it is live
      ok  batch removed from downstream tables
      ok  tables equal the reference
PASS  changed_after_publish  (1.35 s)
      ok  new version held for approval
      ok  refused without an identity
      ok  approver recorded
      ok  tables equal the reference

14 of 14 scenarios passed, 62 checks
```

</details>

**A dashboard with working buttons.** Start `python -m sentineldata.local.server`, then in a second terminal:

```bash
SENTINEL_API=http://127.0.0.1:8787 streamlit run dashboard/app.py
# Windows PowerShell:  $env:SENTINEL_API="http://127.0.0.1:8787"; streamlit run dashboard/app.py
```

**Reproduce every number.** `python scripts/prepare_data.py` downloads 85 MB and cuts it into 360 batches. `make train results` (or the commands in the [Makefile](Makefile)) does the rest in about five minutes.

**Deploy to AWS.** In AWS CloudShell, `bash scripts/deploy.sh you@example.com` creates everything and runs a live test. Details: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## How it was measured

- **Split.** Days 1 to 21 of January fit the model and 8 to 31 set the limits. February and March are the test period.
- **Detection.** Eleven kinds of damage at 22 settings, each in 24 randomly chosen test batches, plus all 236 untouched batches. Precision depends on this mix, so the false alarm rate is the better guide to daily use. At least 7 of the 13 false alarms fall on the blizzard, the February 18 snowfall or the clock change.
- **Two changes were made after a first look at the test period.** The limit for backwards trips was hand-set and too tight, so it was recalibrated from January. Truncated files were only warned about, so a rule now blocks them. Before that, recall was 87.3% and precision 96.2%.
- **Integrity.** The reference totals are computed from the source files in DuckDB SQL that shares no code with the pipeline.
- **The operator in the replay is a script.** It releases the genuine anomalies that a person would have reviewed.

## Project layout

```text
src/sentineldata/core       contract, checks, drift, model, diagnosis, lineage, tables, storage
src/sentineldata/handlers   the Lambda functions
src/sentineldata/local      local AWS emulation, failure scenarios, API server
src/sentineldata/config     data contract and lineage (start here for another dataset)
statemachine/  template.yaml  Dockerfile      the AWS stack
scripts/       prepare, train, evaluate, replay, cost, charts, deploy
dashboard/     Streamlit app and the recorded run
sql/           Athena queries (results: docs/results/analytics.md)
tests/         unit, workflow, API, scenario and infrastructure tests
```

## Data

[NYC Taxi and Limousine Commission trip records](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page), yellow taxis, through the CSV copies kept by [DataTalksClub](https://github.com/DataTalksClub/nyc-tlc-data). One day is included in `data/sample`.

## License

[MIT](LICENSE)

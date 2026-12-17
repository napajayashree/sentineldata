# SentinelData

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)

**When a revenue dashboard drops 40% overnight, is the business in trouble or is the data broken?**

SentinelData sits between incoming files and the tables people rely on. It checks every batch, holds back the bad ones, names the likely cause and the affected dashboards, and replays the corrected file with proof that the numbers add up again. It is built for AWS (S3, SQS, Lambda, Step Functions, DynamoDB, Athena) and runs on a laptop without an AWS account.

![Dashboard](docs/images/dashboard_overview.png)

## Results

Measured on 4.67 million real NYC taxi trips from January to March 2021. The models were trained on January only. `docs/results` holds the raw output.

| | Target | Measured |
| --- | --- | --- |
| Trips processed end to end | 1 to 5 million | **4,865,742** delivered, including repeats and bad files |
| Downstream days equal to an independent SQL calculation | all | **90 of 90**, to the cent |
| Failure scenarios handled end to end | 8 to 10 | **14 of 14** |
| Damaged batches detected (recall) | above 90% | **87.1%** (460 of 528), target missed |
| Precision | above 90% | **97.3%** |
| False alarms on untouched batches | | **5.5%** (13 of 236) |
| Right cause ranked first, among detected batches | | **97.8%** |
| Time from upload to incident | under 60 s | **0.2 s** on a local emulation |
| Time from corrected file to verified tables | under 5 min | **0.3 s** on a local emulation |
| Estimated AWS cost of the whole three-month replay | $10 to $30 | **about $0.45** |

> **Please read this with the numbers.** AWS is emulated with [Moto](https://github.com/getmoto/moto): the real handlers, state machine and conditional writes run, but there is no network delay, cold start or IAM enforcement. The stack has not been deployed to a live account yet. The cost is calculated from counted calls and list prices.

### Each layer catches what the one before cannot

![Detection by layer](docs/images/detection_matrix.png)

Rules alone find 59% of the damage, statistics raise it to 83%, and the Isolation Forest adds the one case neither can see: **amounts attached to the wrong trips**, where every column still looks normal by itself.

The misses are in the subtle settings: an 8% currency error, or 30% of the amounts misplaced. And when the forest does fire, it usually only warns: the batch is published with an open incident, not blocked.

### It also found things nobody planted

- **A date-format bug in the public data.** In records without a vendor, the minute of the timestamp is often the month number. It explains 18,427 trips that end before they start.
- **The blizzard of 1 February 2021** and the **hour skipped by daylight saving** on 14 March.

The evidence is in [docs/FINDINGS.md](docs/FINDINGS.md).

![Real events](docs/images/real_events.png)

## An incident, start to finish

Amounts in the morning batch of 2 March were multiplied by 1.35, as a double currency conversion would do. Totals still added up, so every rule passed. The statistics did not.

![Incident](docs/images/dashboard_incident.png)

The batch was held, the tables kept their last good state, finance's dashboard and report were listed as waiting, and the corrected file was replayed and verified.

## How it works

```mermaid
flowchart LR
    P[Producer] -->|Parquet| RAW[(S3 raw)]
    RAW --> Q[SQS] --> ING[Lambda<br/>ingest]
    Q -.->|3 failures| DLQ[Dead-letter queue]
    ING --> SFN
    subgraph SFN[Step Functions]
        V[Validate] --> D[Detect] --> C{Safe?}
        C -->|yes| PUB[Publish] --> RB[Rebuild and verify] --> CL[Close incidents]
        C -->|no| QU[Quarantine] --> INV[Investigate]
    end
    PUB --> VAL[(S3 validated)]
    RB --> M[(S3 marts)] --> ATH[Athena]
    QU --> QS[(S3 quarantine)]
    INV --> SNS[SNS alert]
    INV -.->|optional| BR[Bedrock]
    EB[EventBridge<br/>schedule] --> FR[Freshness check] --> SNS
    SFN <--> DDB[(DynamoDB<br/>state, baselines, incidents)]
    DDB <--> API[API Gateway + Lambda<br/>IAM auth] <--> UI[Streamlit dashboard]
    API -->|release or recall| SFN
```

| Question | Answer |
| --- | --- |
| What if an event or a file arrives twice? | Claims, a content hash and whole-day rebuilds make it harmless. |
| Who is affected? | Column-level lineage. Missing passenger counts are not reported to finance. |
| What does it do without asking? | Ignore duplicates, retry, replay corrected files that pass. Overrides need a named person and a reason. |
| Does AI decide anything? | No. Causes come from inspectable rules. A Bedrock model can phrase them, must cite evidence and is off by default. |

The reasoning and the known limits are in [docs/DESIGN.md](docs/DESIGN.md).

## Run it

Python 3.13 (3.12 should work too). No AWS account needed.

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
      ok  copy recognised despite new name and row order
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
- **Detection.** Eleven kinds of damage at 22 settings, each in 24 randomly chosen test batches, plus all 236 untouched batches. Precision depends on this mix, so the false alarm rate is the better guide to daily use. At least 7 of the 13 false alarms fall on the blizzard, the 18 February snowfall or the clock change.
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

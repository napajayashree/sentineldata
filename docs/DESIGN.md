# Design decisions

## Processing the same thing twice is normal

S3 notifications, SQS and Step Functions can all repeat themselves. Four barriers deal with it, each for a different case:

| What repeats | What stops it |
| --- | --- |
| The same S3 event | A conditional write claims `key + ETag`. The workflow's execution name is the same claim id, so a crash between the two steps is harmless. |
| The same rows under another file name | A hash of the content that ignores row order, column order and compression |
| A task that had already finished | Every task writes to a fixed key, so a repeat overwrites its own output |
| A batch landing while its day is being rebuilt | A version counter per day: if it moved during a rebuild, the rebuild runs again |

Downstream tables are always rebuilt a whole day at a time. Nothing is ever added to a running total, so nothing can be counted twice. It costs some extra compute and removes a class of bugs.

## Three layers of detection

| Layer | Sees | Cannot see |
| --- | --- | --- |
| Contract rules | Schema, nulls, ranges, totals, duplicates, incomplete windows | Values that are plausible one by one |
| Statistics (PSI, volume, null rates against the last 28 batches of the same window) | A column whose distribution moved | Columns that are each fine but no longer fit together |
| Isolation Forest (distance, time, fare and their ratios) | Amounts attached to the wrong trips | Small shares of such rows |

Statistical limits come from January: 1.5 times the largest deviation seen in good batches warns, 3 times blocks, with a minimum so tiny changes stay quiet.

## Block or warn

Money columns and broken contract rules block a batch. A change in where or when people travel only warns, because that is usually the world changing and not the data breaking.

## The platform acts alone only where it can prove the result

- **Alone:** ignore a duplicate, retry a failed step, replay a corrected file that passes every check.
- **With a person:** release a held batch, replace a published batch, recall a published batch. The API takes the approver's name from the IAM signature, not from the request.
- **After every recovery:** row counts and revenue in cents are added up again by a separate route. A mismatch fails the workflow.

It never "repairs" values, such as dividing a suspicious fare by 100. A guess that looks right is worse than a gap that is visible.

## The language model has no authority

Bedrock is optional and off by default. The model may only choose among causes the rules have ranked and must cite evidence ids that exist, otherwise its answer is dropped. It cannot call anything.

## Choices that keep it cheap

Glue partition projection in place of crawlers, on-demand DynamoDB, log-based metrics, no NAT gateway and no endpoint that runs around the clock.

## Known limits

- Two *different* files for the same batch arriving at the same moment are not serialised. Each one is checked, but the last to publish wins.
- Baselines assume batches of one window arrive roughly in order.
- The demand for a person during a storm or on a holiday is by design, but a calendar or weather feed would reduce it.
- `GET /overview` reads every batch and incident. That is fine for thousands, not for millions.

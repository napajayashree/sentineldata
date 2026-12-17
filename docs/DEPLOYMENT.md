# Deploy to AWS

The template passes `sam validate --lint` and the test suite compares its IAM policies with the calls the code makes. It has **not been deployed to a live account yet**, so expect to adjust something on the first try.

## One command, in the browser

AWS CloudShell already has the AWS CLI, SAM CLI, Docker and your sign-in, so nothing has to be installed and no access key is created.

1. Sign in to the [AWS console](https://console.aws.amazon.com/cloudshell/home?region=us-east-1) as an administrator and open CloudShell.
2. Run this with your own GitHub name and email address:

```bash
git clone https://github.com/YOUR_USERNAME/sentineldata.git && cd sentineldata
bash scripts/deploy.sh you@example.com
```

The script builds and pushes the image, creates the stack, uploads the model and then runs a live test: three good batches, a duplicate, a batch with amounts 100 times too high, its corrected file, the API and an Athena query. The measurements go to `docs/results/aws_run.md`. Expect 15 to 25 minutes, and press a key now and then: CloudShell closes when it is idle.

Confirm the email from AWS Notifications if you want the alerts.

The same script works on a computer with the AWS CLI, SAM CLI and Docker.

## Afterwards

```bash
out() { aws cloudformation describe-stacks --stack-name sentineldata \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
```

**Dashboard on live data.** On your computer, signed in to AWS: `SENTINEL_API=$(out ApiUrl) streamlit run dashboard/app.py`. A user who is not an administrator needs the policy in the output `DashboardPolicyArn`.

**More data.** `python scripts/prepare_data.py`, then `python scripts/replay_aws.py --bucket $(out BucketName) --table $(out TableName) --last 2021-01-10`.

**Break something on purpose**

```bash
python - <<'PY'
import pandas as pd
from sentineldata.core.failures import inject
inject(pd.read_parquet("data/batches/2021-01-11-w2.parquet"), "unit_error").to_parquet("/tmp/bad.parquet", index=False)
PY
aws s3 cp /tmp/bad.parquet s3://$(out BucketName)/raw/yellow_trips/dt=2021-01-11/window=2/part-0.parquet
```

**Queries.** Choose the workgroup `sentineldata-dev` and the database `sentineldata_dev` in Athena, then run the files in `sql/`.

**Written explanations.** Add `BedrockModelId=<model or inference profile id>` to the parameters. The model needs access in your account and support for tool use.

**Remove everything.** `bash scripts/teardown.sh` deletes the stack, the image and all data after asking you to confirm.

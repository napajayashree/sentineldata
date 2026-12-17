#!/usr/bin/env bash
# Delete everything deploy.sh created, including all data in the bucket. Asks first.
set -euo pipefail
STACK=sentineldata
export AWS_DEFAULT_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}" SAM_CLI_TELEMETRY=0
BUCKET=$(aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='BucketName'].OutputValue" --output text)
[[ "$BUCKET" == sentineldata-* ]] || { echo "No SentinelData bucket found in $AWS_DEFAULT_REGION."; exit 1; }

echo "This permanently deletes the stack $STACK, its tables, the image and every object in $BUCKET."
read -r -p "Type delete to continue: " answer
[[ "$answer" == delete ]] || { echo "Nothing was deleted."; exit 1; }

sam delete --stack-name "$STACK" --no-prompts
python3 - "$BUCKET" <<'PY'
import sys

import boto3

bucket = boto3.resource("s3").Bucket(sys.argv[1])
bucket.object_versions.delete()     # the bucket is versioned: plain deletes would leave the data behind
bucket.delete()
PY
aws ecr delete-repository --repository-name "$STACK" --force >/dev/null
echo "Everything is gone. SAM keeps one small stack of its own, aws-sam-cli-managed-default."

#!/usr/bin/env bash
# Deploy SentinelData to the AWS account you are signed in to, then test it with real data.
# Made for AWS CloudShell; also works wherever the AWS CLI, SAM CLI and Docker are installed.
#
#   bash scripts/deploy.sh you@example.com
set -euo pipefail
cd "$(dirname "$0")/.."

EMAIL="${1:-}"
[[ "$EMAIL" == *@*.* ]] || { echo "Usage: bash scripts/deploy.sh you@example.com"; exit 1; }
for tool in aws sam docker; do command -v "$tool" >/dev/null || { echo "Missing: $tool"; exit 1; }; done

STACK=sentineldata
export AWS_REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
export AWS_DEFAULT_REGION="$AWS_REGION"
export SAM_CLI_TELEMETRY=0 BUILDX_NO_DEFAULT_ATTESTATIONS=1   # Lambda rejects images with attestations
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REGISTRY="$ACCOUNT.dkr.ecr.$AWS_REGION.amazonaws.com"
out() { aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }

echo "Deploying to account ending in ${ACCOUNT: -4}, region $AWS_REGION"

echo "== 1 of 4: container image (several minutes the first time)"
aws ecr describe-repositories --repository-names "$STACK" >/dev/null 2>&1 || aws ecr create-repository --repository-name "$STACK" >/dev/null
aws ecr get-login-password | docker login --username AWS --password-stdin "$REGISTRY" >/dev/null 2>&1
docker build --quiet --platform linux/amd64 -t "$STACK" . >/dev/null
TAG=$(docker image inspect --format '{{.Id}}' "$STACK" | cut -d: -f2 | cut -c1-12)
IMAGE="$REGISTRY/$STACK:$TAG"
docker tag "$STACK" "$IMAGE"
docker push --quiet "$IMAGE" >/dev/null

echo "== 2 of 4: AWS resources"
sam deploy --template-file template.yaml --stack-name "$STACK" --capabilities CAPABILITY_IAM --resolve-s3 \
  --image-repository "$REGISTRY/$STACK" --no-confirm-changeset --no-fail-on-empty-changeset \
  --parameter-overrides "AlertEmail=$EMAIL" "ImageUri=$IMAGE"

echo "== 3 of 4: detection model"
BUCKET=$(out BucketName)
aws s3 cp models/v1 "s3://$BUCKET/models/v1" --recursive --only-show-errors

echo "== 4 of 4: live test with real taxi data"
eval "$(aws configure export-credentials --format env)"       # short-lived; handed to the container, never printed
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/work" -w /work --entrypoint python \
  -e HOME=/tmp -e PYTHONPATH=/var/task -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION \
  -e LAKE_BUCKET="$BUCKET" -e STATE_TABLE="$(out TableName)" -e STATE_MACHINE_ARN="$(out StateMachineArn)" \
  -e API_URL="$(out ApiUrl)" -e WORKGROUP="$(out Workgroup)" -e DATABASE="$(out DatabaseName)" \
  "$STACK" scripts/demo_aws.py

echo
echo "Deployed and tested. Remove everything with: bash scripts/teardown.sh"

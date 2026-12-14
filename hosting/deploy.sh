#!/usr/bin/env bash
# Run explicitly from a workstation with Docker Buildx.
set -euo pipefail
cd "$(dirname "$0")/.."
region="${AWS_REGION:-us-east-1}"
repo=tokenomics-h5
if [[ "${1:-}" != "--deploy" || $# != 1 ]]; then
  echo "Usage: AWS_REGION=us-east-1 bash hosting/deploy.sh --deploy" >&2
  exit 2
fi
case "$region" in
  us-east-1|us-east-2|us-west-2) ;;
  *) echo 'Choose a supported US region for the H5 US inference profile.' >&2; exit 2 ;;
esac

account=$(aws sts get-caller-identity --region "$region" --query Account --output text)
registry="$account.dkr.ecr.$region.amazonaws.com"
echo "Deploying $repo in $account / $region" >&2
tag="$(git rev-parse --short=12 HEAD)-$(date -u +%Y%m%d%H%M%S)"
image="$registry/$repo:$tag"
docker buildx build --platform linux/arm64 --provenance=false --load \
  --file hosting/Dockerfile --tag "$image" .
if ! aws ecr describe-repositories --region "$region" --repository-names "$repo" >/dev/null; then
  aws ecr create-repository --region "$region" --repository-name "$repo" \
    --image-tag-mutability IMMUTABLE --image-scanning-configuration scanOnPush=true >/dev/null
fi
aws ecr get-login-password --region "$region" | docker login --username AWS --password-stdin "$registry"
docker push "$image"
aws cloudformation deploy --region "$region" --stack-name "$repo" \
  --template-file hosting/runtime.yaml --capabilities CAPABILITY_IAM \
  --parameter-overrides "ImageTag=$tag"
aws cloudformation describe-stacks --region "$region" --stack-name "$repo" \
  --query 'Stacks[0].Outputs[?OutputKey==`RuntimeArn`].OutputValue' --output text

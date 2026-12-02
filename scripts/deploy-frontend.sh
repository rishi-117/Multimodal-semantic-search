#!/usr/bin/env bash
set -euo pipefail
: "${S3_FRONTEND_BUCKET:?Set S3_FRONTEND_BUCKET to your frontend bucket name}"
command -v aws >/dev/null || { echo "Install and configure the AWS CLI first." >&2; exit 1; }
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root/Frontend"
npm ci
npm run build
# Use short caching for unversioned files and immutable caching for Vite's hashed assets.
aws s3 sync dist/ "s3://${S3_FRONTEND_BUCKET}/" --exclude 'assets/*' --cache-control 'no-cache'
aws s3 sync dist/assets/ "s3://${S3_FRONTEND_BUCKET}/assets/" --cache-control 'public,max-age=31536000,immutable'
if [[ -n "${CLOUDFRONT_DISTRIBUTION_ID:-}" ]]; then
  aws cloudfront create-invalidation --distribution-id "$CLOUDFRONT_DISTRIBUTION_ID" --paths '/*'
fi

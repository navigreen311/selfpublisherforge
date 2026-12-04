#!/usr/bin/env bash
# =============================================================================
# bootstrap-state.sh — create one environment's Terraform state bucket and
# lock table (run once per environment, before the first `terraform init`).
# =============================================================================
#
# Usage:
#   infra/bootstrap/bootstrap-state.sh <environment> [--account-id <id>] [--region <r>] [--dry-run]
#
#   infra/bootstrap/bootstrap-state.sh staging --account-id 123456789012
#   infra/bootstrap/bootstrap-state.sh production --account-id 123456789012 --dry-run
#
# Creates, if missing (safe to re-run; existing resources are left alone and
# their settings re-applied):
#   * S3 bucket  <project>-<env>-terraform-state  — versioned, AES256 by
#     default, all public access blocked, TLS-only bucket policy, old state
#     versions expired after 90 days.
#   * DynamoDB   <project>-<env>-terraform-locks  — LockID hash key,
#     on-demand billing, point-in-time recovery.
#
# The names match infra/terraform/backends/<env>.s3.tfbackend. If you change
# them (S3 bucket names are global, so "already owned by another account" is
# possible), pass --bucket/--table and edit that backend file to match.
#
# --account-id makes the script refuse to touch any account but that one,
# so a shell still holding another environment's credentials cannot create
# state resources in the wrong place. It is strongly recommended.
#
# Needs: aws CLI v2 with credentials for the target account. Writes no
# secrets and reads none.
# =============================================================================

set -euo pipefail

PROJECT="${PROJECT:-selfpublisherforge}"
REGION="us-east-1"
ACCOUNT_ID=""
DRY_RUN=0
BUCKET=""
TABLE=""
ENVIRONMENT=""

usage() {
    sed -n '7,11p' "$0" | sed 's/^# \{0,1\}//'
    exit "${1:-0}"
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --account-id) ACCOUNT_ID="${2:?--account-id needs a value}"; shift 2 ;;
        --region) REGION="${2:?--region needs a value}"; shift 2 ;;
        --bucket) BUCKET="${2:?--bucket needs a value}"; shift 2 ;;
        --table) TABLE="${2:?--table needs a value}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) usage 0 ;;
        -*) echo "Unknown option: $1" >&2; usage 2 ;;
        *)
            if [[ -n "$ENVIRONMENT" ]]; then echo "Only one environment, got '$ENVIRONMENT' and '$1'" >&2; exit 2; fi
            ENVIRONMENT="$1"; shift ;;
    esac
done

if [[ -z "$ENVIRONMENT" ]]; then usage 2; fi
if [[ ! "$ENVIRONMENT" =~ ^[a-z][a-z0-9-]{1,20}$ ]]; then
    echo "Environment must be lowercase letters, digits and hyphens (got '$ENVIRONMENT')." >&2
    exit 2
fi

BUCKET="${BUCKET:-${PROJECT}-${ENVIRONMENT}-terraform-state}"
TABLE="${TABLE:-${PROJECT}-${ENVIRONMENT}-terraform-locks}"

run() {
    echo "+ $*"
    if [[ "$DRY_RUN" -eq 0 ]]; then
        "$@"
    fi
}

echo "Environment: $ENVIRONMENT"
echo "Region:      $REGION"
echo "Bucket:      $BUCKET"
echo "Lock table:  $TABLE"
[[ "$DRY_RUN" -eq 1 ]] && echo "(dry run: printing commands, changing nothing)"

if [[ "$DRY_RUN" -eq 0 ]]; then
    CALLER_ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
    echo "Credentials: account $CALLER_ACCOUNT"
    if [[ -n "$ACCOUNT_ID" && "$CALLER_ACCOUNT" != "$ACCOUNT_ID" ]]; then
        echo "Refusing: credentials are for account $CALLER_ACCOUNT, --account-id says $ACCOUNT_ID." >&2
        exit 1
    fi
fi

# --- S3 state bucket ---------------------------------------------------------
bucket_exists=0
if [[ "$DRY_RUN" -eq 0 ]] && aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then
    bucket_exists=1
    echo "Bucket $BUCKET exists; re-applying its settings."
fi

if [[ "$bucket_exists" -eq 0 ]]; then
    if [[ "$REGION" == "us-east-1" ]]; then
        run aws s3api create-bucket --bucket "$BUCKET" --region "$REGION"
    else
        run aws s3api create-bucket --bucket "$BUCKET" --region "$REGION" \
            --create-bucket-configuration "LocationConstraint=$REGION"
    fi
fi

run aws s3api put-bucket-versioning --bucket "$BUCKET" \
    --versioning-configuration Status=Enabled

run aws s3api put-bucket-encryption --bucket "$BUCKET" \
    --server-side-encryption-configuration \
    '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"},"BucketKeyEnabled":true}]}'

run aws s3api put-public-access-block --bucket "$BUCKET" \
    --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true

run aws s3api put-bucket-ownership-controls --bucket "$BUCKET" \
    --ownership-controls 'Rules=[{ObjectOwnership=BucketOwnerEnforced}]'

TLS_POLICY=$(cat <<JSON
{"Version":"2012-10-17","Statement":[{"Sid":"DenyInsecureTransport","Effect":"Deny","Principal":"*","Action":"s3:*","Resource":["arn:aws:s3:::${BUCKET}","arn:aws:s3:::${BUCKET}/*"],"Condition":{"Bool":{"aws:SecureTransport":"false"}}}]}
JSON
)
run aws s3api put-bucket-policy --bucket "$BUCKET" --policy "$TLS_POLICY"

run aws s3api put-bucket-lifecycle-configuration --bucket "$BUCKET" \
    --lifecycle-configuration \
    '{"Rules":[{"ID":"expire-old-state-versions","Status":"Enabled","Filter":{},"NoncurrentVersionExpiration":{"NoncurrentDays":90},"AbortIncompleteMultipartUpload":{"DaysAfterInitiation":7}}]}'

# --- DynamoDB lock table -----------------------------------------------------
table_exists=0
if [[ "$DRY_RUN" -eq 0 ]] && aws dynamodb describe-table --table-name "$TABLE" --region "$REGION" >/dev/null 2>&1; then
    table_exists=1
    echo "Lock table $TABLE exists."
fi

if [[ "$table_exists" -eq 0 ]]; then
    run aws dynamodb create-table \
        --table-name "$TABLE" \
        --attribute-definitions AttributeName=LockID,AttributeType=S \
        --key-schema AttributeName=LockID,KeyType=HASH \
        --billing-mode PAY_PER_REQUEST \
        --region "$REGION"
    run aws dynamodb wait table-exists --table-name "$TABLE" --region "$REGION"
fi

run aws dynamodb update-continuous-backups \
    --table-name "$TABLE" \
    --point-in-time-recovery-specification PointInTimeRecoveryEnabled=true \
    --region "$REGION"

echo
echo "Done. Next:"
echo "  cd infra/terraform"
echo "  terraform init -reconfigure -backend-config=backends/${ENVIRONMENT}.s3.tfbackend"

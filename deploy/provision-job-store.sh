#!/usr/bin/env bash
# Provision the database and the dedicated temporary results bucket.
set -euo pipefail
PROJECT_ID="${1:?project required}"
REGION="${2:?region required}"
DATABASE="${3:?database required}"
BUCKET="${4:?bucket required}"
WEB_SA="${5:?web service account required}"
WORKER_SA="${6:?worker service account required}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! gcloud firestore databases describe --project="$PROJECT_ID" --database="$DATABASE" >/dev/null 2>&1; then
  gcloud firestore databases create --project="$PROJECT_ID" --database="$DATABASE" \
    --location="$REGION" --type=firestore-native
fi
gcloud firestore fields ttls update expires_at --project="$PROJECT_ID" --database="$DATABASE" \
  --collection-group=healer_jobs --enable-ttl --async

if ! gcloud storage buckets describe "gs://$BUCKET" --project="$PROJECT_ID" >/dev/null 2>&1; then
  gcloud storage buckets create "gs://$BUCKET" --project="$PROJECT_ID" --location="$REGION" \
    --uniform-bucket-level-access --public-access-prevention --soft-delete-duration=0
fi
gcloud storage buckets update "gs://$BUCKET" --project="$PROJECT_ID" \
  --uniform-bucket-level-access --public-access-prevention --soft-delete-duration=0 \
  --lifecycle-file="$ROOT_DIR/results-lifecycle.json"

for account in "$WEB_SA" "$WORKER_SA"; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:$account" \
    --role=roles/datastore.user \
    --condition="title=healer-$DATABASE,expression=resource.name == 'projects/$PROJECT_ID/databases/$DATABASE'" >/dev/null
  gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" --member="serviceAccount:$account" \
    --role=roles/storage.objectViewer >/dev/null
done
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" --member="serviceAccount:$WORKER_SA" \
  --role=roles/storage.objectCreator >/dev/null

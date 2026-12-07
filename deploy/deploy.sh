#!/usr/bin/env bash
# Deploy garmin-mcp to Cloud Run.
# One-time setup below sets up Secret Manager + GCS bucket. Re-runs of `gcloud run deploy`
# pick up code changes. Adjust PROJECT/REGION as needed.
set -euo pipefail

PROJECT="${PROJECT:-garmin-mcp-494916}"
REGION="${REGION:-us-central1}"
SERVICE="${SERVICE:-garmin-mcp}"
BUCKET="${BUCKET:-${PROJECT}-garmin-session}"  # holds the MCP OAuth token store
SA="${SA:-garmin-mcp-runtime}"
SA_EMAIL="${SA}@${PROJECT}.iam.gserviceaccount.com"
SERVER_URL="${SERVER_URL:-https://garmin.antonjackson.com}"

usage() {
  cat <<EOF
Usage: $0 <command>

Commands:
  setup    One-time: enable APIs, create bucket, service account, secrets
  secrets  Create/update the Garmin Personal API key + MCP auth/OAuth secrets
  api-key  Rotate only the Garmin Personal API key (new secret version)
  deploy   Build + deploy to Cloud Run (idempotent)
EOF
}

cmd="${1:-}"
case "$cmd" in
  setup)
    gcloud config set project "$PROJECT"
    gcloud services enable run.googleapis.com cloudbuild.googleapis.com \
      secretmanager.googleapis.com storage.googleapis.com
    gsutil mb -l "$REGION" "gs://${BUCKET}" || true
    gcloud iam service-accounts create "$SA" --display-name="garmin-mcp runtime" || true
    # Wait for IAM propagation before binding policies.
    for i in 1 2 3 4 5 6 7 8 9 10; do
      gcloud iam service-accounts describe "$SA_EMAIL" >/dev/null 2>&1 && break
      sleep 3
    done
    gcloud projects add-iam-policy-binding "$PROJECT" \
      --member="serviceAccount:${SA_EMAIL}" --role="roles/secretmanager.secretAccessor"
    gsutil iam ch "serviceAccount:${SA_EMAIL}:objectAdmin" "gs://${BUCKET}"
    echo "Setup complete. Next: $0 secrets"
    ;;

  secrets)
    read -rsp "Garmin Personal API key: " api_key; echo
    token="$(openssl rand -hex 32)"
    oauth_secret="$(openssl rand -hex 32)"
    printf '%s' "$api_key" | gcloud secrets create garmin-personal-api-key --data-file=- 2>/dev/null \
      || printf '%s' "$api_key" | gcloud secrets versions add garmin-personal-api-key --data-file=-
    printf '%s' "$token"    | gcloud secrets create mcp-auth-token  --data-file=- 2>/dev/null \
      || printf '%s' "$token"    | gcloud secrets versions add mcp-auth-token  --data-file=-
    printf '%s' "$oauth_secret" | gcloud secrets create oauth-client-secret --data-file=- 2>/dev/null \
      || printf '%s' "$oauth_secret" | gcloud secrets versions add oauth-client-secret --data-file=-
    echo
    echo "MCP_AUTH_TOKEN (Claude Desktop):"
    echo "$token"
    echo
    echo "OAUTH_CLIENT_SECRET (claude.ai web — registered with the client):"
    echo "$oauth_secret"
    ;;

  api-key)
    # Garmin keys expire (30 days to 1 year). Create a new one at
    # https://connect.garmin.com/app/settings/personalApiToken first; running
    # instances pick up the new version on their next cold start.
    read -rsp "Garmin Personal API key: " api_key; echo
    printf '%s' "$api_key" | gcloud secrets create garmin-personal-api-key --project="$PROJECT" --data-file=- 2>/dev/null \
      || printf '%s' "$api_key" | gcloud secrets versions add garmin-personal-api-key --project="$PROJECT" --data-file=-
    ;;

  deploy)
    gcloud run deploy "$SERVICE" \
      --source=. \
      --project="$PROJECT" \
      --region="$REGION" \
      --service-account="$SA_EMAIL" \
      --allow-unauthenticated \
      --min-instances=0 \
      --max-instances=1 \
      --concurrency=10 \
      --memory=512Mi \
      --timeout=3600 \
      --set-env-vars="GARMIN_SESSION_BUCKET=${BUCKET},SERVER_URL=${SERVER_URL},OAUTH_CLIENT_ID=garmin-mcp" \
      --set-secrets="GARMIN_PERSONAL_API_KEY=garmin-personal-api-key:latest,MCP_AUTH_TOKEN=mcp-auth-token:latest,OAUTH_CLIENT_SECRET=oauth-client-secret:latest"
    ;;

  *)
    usage; exit 1 ;;
esac

# Deploying Unhold on Google Cloud Platform (Cloud Run + Cloud SQL PostgreSQL)

This guide deploys **Unhold** (Core CMS + Operations Console + Consumer App + Google ADK / Gemini Live Voice Agents) on **Google Cloud Run** backed by **Cloud SQL for PostgreSQL 16**.

On first startup against an empty PostgreSQL database, Unhold's built-in idempotent bootstrap (`cms/bootstrap.py`, controlled by `CMS_AUTO_SEED=1`) acquires a PostgreSQL advisory lock and automatically seeds:
- Clients, Products, and all **3 Programs** (`SAPP_CC`, `PAYTM_CL`, `PERS_LOAN`)
- Deterministic Policies & **Agent Policies** (including all 27 waiver gating instructions)
- **Voice Agents** (`adk.inbound`, `adk.query_specialist`, `adk.support_specialist`, `adk.complaint_specialist`, `adk.predue`, `adk.collections`), RBAC Roles, Teams, and Request Catalogue (104 codes)
- All **14 canonical Simulation Workflows** (28 accounts across all programs with KBA profiles & DOB)

Subsequent container starts or scale-outs detect the existing data and boot immediately without re-seeding.

---

## 1. Prerequisites & Environment Variables

```bash
export PROJECT_ID="your-gcp-project-id"
export REGION="asia-south1"                  # Mumbai (lowest latency for en-IN / hi-IN)
export SERVICE_NAME="unhold"
export REPO_NAME="unhold-repo"
export SQL_INSTANCE="unhold-pg"
export DB_NAME="unhold"
export DB_USER="unhold_app"
export DB_PASS="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9')"
export ACTOR_SECRET="$(openssl rand -hex 32)"
export GEMINI_KEY="your-gemini-api-key"

gcloud config set project "$PROJECT_ID"
```

Enable the required GCP APIs:

```bash
gcloud services enable \
  run.googleapis.com \
  sqladmin.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com \
  secretmanager.googleapis.com
```

---

## 2. Create Cloud SQL (PostgreSQL 16)

```bash
gcloud sql instances create "$SQL_INSTANCE" \
  --database-version=POSTGRES_16 \
  --edition=ENTERPRISE \
  --tier=db-custom-1-3840 \
  --region="$REGION" \
  --storage-type=SSD \
  --storage-size=20GB

gcloud sql databases create "$DB_NAME" --instance="$SQL_INSTANCE"
gcloud sql users create "$DB_USER" --instance="$SQL_INSTANCE" --password="$DB_PASS"

export INSTANCE_CONNECTION_NAME="$(gcloud sql instances describe "$SQL_INSTANCE" --format='value(connectionName)')"
echo "Cloud SQL connection: $INSTANCE_CONNECTION_NAME"
```

---

## 3. Store Secrets in Secret Manager

```bash
printf '%s' "$GEMINI_KEY" | gcloud secrets create unhold-gemini-api-key --data-file=-
printf '%s' "$ACTOR_SECRET" | gcloud secrets create unhold-actor-secret --data-file=-

# Cloud SQL Unix-socket PostgreSQL URL (automatically normalized to postgresql+psycopg://)
printf 'postgresql+psycopg://%s:%s@/%s?host=/cloudsql/%s' \
  "$DB_USER" "$DB_PASS" "$DB_NAME" "$INSTANCE_CONNECTION_NAME" \
  | gcloud secrets create unhold-database-url --data-file=-
```

Grant the Cloud Run runtime service account access to these secrets and Cloud SQL:

```bash
export PROJECT_NUMBER="$(gcloud projects describe "$PROJECT_ID" --format='value(projectNumber)')"
export RUN_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"

for SECRET in unhold-gemini-api-key unhold-actor-secret unhold-database-url; do
  gcloud secrets add-iam-policy-binding "$SECRET" \
    --member="serviceAccount:${RUN_SA}" \
    --role="roles/secretmanager.secretAccessor"
done

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${RUN_SA}" \
  --role="roles/cloudsql.client"
```

---

## 4. Build & Push the Container Image

```bash
gcloud artifacts repositories create "$REPO_NAME" \
  --repository-format=docker \
  --location="$REGION" \
  --description="Unhold container images"

export IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO_NAME}/${SERVICE_NAME}:latest"

gcloud builds submit --tag "$IMAGE_URI" .
```

---

## 5. Deploy to Cloud Run

Key flags for real-time Gemini Live WebSockets + Cloud SQL:
- `--session-affinity`: pins WebSocket connections to the same instance
- `--timeout=3600`: allows live voice calls up to 60 minutes (default 5m would drop long calls)
- `--min-instances=1`: avoids cold starts on incoming calls and keeps in-memory ADK sessions warm
- `--add-cloudsql-instances`: mounts the Cloud SQL Unix socket at `/cloudsql/...`

```bash
gcloud run deploy "$SERVICE_NAME" \
  --image="$IMAGE_URI" \
  --region="$REGION" \
  --platform=managed \
  --allow-unauthenticated \
  --add-cloudsql-instances="$INSTANCE_CONNECTION_NAME" \
  --session-affinity \
  --timeout=3600 \
  --cpu=2 \
  --memory=2Gi \
  --min-instances=1 \
  --max-instances=5 \
  --set-env-vars="CMS_ENV=production,CMS_ENFORCE_RBAC=1,CMS_AUTO_SEED=1,CMS_CONSUMER_PHONE_LOGIN=1,CMS_EXPOSE_DOCS=1,CMS_TIMEZONE=Asia/Kolkata" \
  --set-secrets="GEMINI_API_KEY=unhold-gemini-api-key:latest,CMS_ACTOR_SECRET=unhold-actor-secret:latest,CMS_DATABASE_URL=unhold-database-url:latest"
```

> **Note on `CMS_ENV` & Operations Console demo usage:**
> - With `CMS_ENV=production`, `app.py` enforces `CMS_ACTOR_SECRET` (HMAC-signed `X-Actor` headers) and `CMS_ENFORCE_RBAC=1`.
> - If you are deploying an **internal demo / staging** instance where operators use the console directly without an upstream signing proxy, set `CMS_ENV=local` (or `CMS_ENFORCE_RBAC=0`) and protect the Cloud Run URL with IAP / IAM instead.

After deployment finishes, fetch the live URL and update `CMS_ALLOWED_ORIGINS` (and `PUBLIC_BASE_URL` if using Twilio):

```bash
export SERVICE_URL="$(gcloud run services describe "$SERVICE_NAME" --region="$REGION" --format='value(status.url)')"
echo "Deployed at: $SERVICE_URL"

gcloud run services update "$SERVICE_NAME" \
  --region="$REGION" \
  --update-env-vars="CMS_ALLOWED_ORIGINS=${SERVICE_URL},PUBLIC_BASE_URL=${SERVICE_URL}"
```

Open:
- Operations Console: `${SERVICE_URL}/console`
- Consumer App: `${SERVICE_URL}/app`
- Health Check: `${SERVICE_URL}/health`

---

## 6. Optional: Persistent Call Recordings & Statement PDFs (Cloud Storage FUSE)

Cloud Run's local filesystem (`/app/var`) is ephemeral across container restarts. To persist recorded call `.wav` files and generated statement PDFs across deploys, mount a Cloud Storage bucket at `/app/var`:

```bash
gcloud storage buckets create "gs://${PROJECT_ID}-unhold-var" --location="$REGION"

gcloud run services update "$SERVICE_NAME" \
  --region="$REGION" \
  --add-volume="name=unhold-var,type=cloud-storage,bucket=${PROJECT_ID}-unhold-var" \
  --add-volume-mount="volume=unhold-var,mount-path=/app/var"
```

---

## 7. Optional: Manual Re-Seed / Reset via Cloud Run Job

You can also run the bootstrap explicitly as a one-off Cloud Run Job (for example, to refresh all 14 simulation workflows to today's date):

```bash
gcloud run jobs create unhold-bootstrap \
  --image="$IMAGE_URI" \
  --region="$REGION" \
  --set-cloudsql-instances="$INSTANCE_CONNECTION_NAME" \
  --set-secrets="CMS_DATABASE_URL=unhold-database-url:latest" \
  --command="python" \
  --args="-m,cms.bootstrap,--force-workflows"

gcloud run jobs execute unhold-bootstrap --region="$REGION" --wait
```

# Deploy to Google Cloud (Cloud Run + Cloud SQL)

A guide for running the same containers on GCP. It isn't exercised by CI, so treat it as a
starting point and check each command against your project.

```text
Cloud Run: inbox-web (nginx + React)  ->  inbox-api (FastAPI)  ->  Cloud SQL for PostgreSQL
           inbox-worker (queue worker, min 1 instance)          ->  model: OpenAI, or vLLM on your GPU servers
Cloud Run job: inbox-migrate (alembic upgrade head)
```

## 0. Variables

```bash
PROJECT=$(gcloud config get-value project)
REGION=us-central1
REPO=$REGION-docker.pkg.dev/$PROJECT/inbox
SQL=$PROJECT:$REGION:inbox-db
```

## 1. Build the images

```bash
gcloud artifacts repositories create inbox --repository-format=docker --location=$REGION
gcloud builds submit backend  --tag $REPO/backend
gcloud builds submit frontend --tag $REPO/web
```

## 2. Database

```bash
gcloud sql instances create inbox-db --database-version=POSTGRES_16 --region=$REGION \
  --edition=enterprise --tier=db-custom-1-3840
gcloud sql databases create inbox --instance=inbox-db
gcloud sql users set-password postgres --instance=inbox-db --password='<strong password>'
```

Create the restricted app role. Connect with `gcloud sql connect inbox-db --user=postgres --database=inbox`
and run `db/init/01-app-role.sql` **with a strong password in place of `inbox_app`**.

Store both connection strings in Secret Manager. Cloud Run mounts Cloud SQL as a Unix socket:

```bash
printf '%s' "postgresql+psycopg://inbox_app:<app password>@/inbox?host=/cloudsql/$SQL" \
  | gcloud secrets create app-db-url --data-file=-
printf '%s' "postgresql+psycopg://postgres:<postgres password>@/inbox?host=/cloudsql/$SQL" \
  | gcloud secrets create migration-db-url --data-file=-
```

The Cloud Run service account needs `roles/cloudsql.client` and
`roles/secretmanager.secretAccessor`.

## 3. Migrate

```bash
gcloud run jobs deploy inbox-migrate --image $REPO/backend --region $REGION \
  --set-cloudsql-instances $SQL --set-secrets MIGRATION_DATABASE_URL=migration-db-url:latest \
  --command alembic --args upgrade,head
gcloud run jobs execute inbox-migrate --region $REGION --wait
```

Create your first company and API key the same way, with
`--command python --args -m,app.admin,create-tenant,--name,...` (see `backend/app/admin.py`).

## 4. API and worker

```bash
COMMON="--image $REPO/backend --region $REGION --add-cloudsql-instances $SQL \
  --set-secrets DATABASE_URL=app-db-url:latest \
  --set-env-vars DEMO_MODE=false,LLM_PROVIDER=openai_compat,LLM_BASE_URL=<model url>,LLM_MODEL=<model>"

gcloud run deploy inbox-api $COMMON --port 8000 --allow-unauthenticated

# The worker answers health checks on $PORT and polls the queue. Keep exactly one instance
# running with CPU always allocated (add more instances if you need throughput; SKIP LOCKED
# makes that safe).
gcloud run deploy inbox-worker $COMMON --command python --args=-m,app.worker \
  --no-cpu-throttling --min-instances 1 --max-instances 1 --no-allow-unauthenticated
```

Put `LLM_API_KEY` in Secret Manager too if the model needs one. To use vLLM on your own GPU
servers, give the services Direct VPC egress to the network the servers are on and point
`LLM_BASE_URL` at `http://<server private IP>:8000/v1`.

## 5. Web

```bash
API_URL=$(gcloud run services describe inbox-api --region $REGION --format 'value(status.url)')
gcloud run deploy inbox-web --image $REPO/web --region $REGION --port 80 \
  --set-env-vars API_UPSTREAM=$API_URL --allow-unauthenticated
```

## 6. Outlook webhooks

Point the Graph subscription at `https://<inbox-api url>/webhooks/graph`, and renew it every
couple of days with Cloud Scheduler triggering a Cloud Run job that runs
`python -m app.mail.graph_subscribe renew`.

# MarketPulse AI — Render + Supabase deployment

This guide matches the included `render.yaml` free-tier blueprint.

## 1. Create the Supabase database

1. Create a Supabase project and choose a strong database password.
2. Open **Project Settings → Database → Connection string**.
3. Select **Session pooler** (port `5432`). Do not choose Transaction pooler.
4. Keep the project reference, host, database name, and password available privately.

Use Session pooler URLs for this deployment. Supabase's direct database endpoint may require IPv6, while Render's free service should use the pooler endpoint.

## 2. Create the three application roles

In Supabase **SQL Editor**, run this after replacing each placeholder with a different strong password:

```sql
CREATE ROLE marketpulse_app LOGIN NOINHERIT NOBYPASSRLS PASSWORD 'REPLACE_APP_PASSWORD';
CREATE ROLE marketpulse_provisioner LOGIN NOINHERIT NOBYPASSRLS PASSWORD 'REPLACE_PROVISIONER_PASSWORD';
CREATE ROLE marketpulse_webhook LOGIN NOINHERIT NOBYPASSRLS PASSWORD 'REPLACE_WEBHOOK_PASSWORD';
```

Do not paste passwords into chat, source files, or Git. The migration/bootstrap scripts configure the required grants and policies. The application roles must remain separate.

## 3. Deploy the Render blueprint

1. Push the extracted project to a private or public GitHub repository.
2. In Render, choose **New → Blueprint** and connect that repository.
3. Render reads `render.yaml` and creates one Free web service and one static site.
4. Before the first successful deploy, fill in the environment variables below on the API service and frontend service.

## 4. Render API environment variables

Use the Session pooler host and port `5432` in every database URL. The username format for Supabase pooler connections is `role.project-ref`.

| Variable | Value |
| --- | --- |
| `MP_ENVIRONMENT` | `production` |
| `MP_DATABASE_URL` | Session pooler URL using `marketpulse_app.project-ref` |
| `MP_DATABASE_PROVISION_URL` | Session pooler URL using `marketpulse_provisioner.project-ref` |
| `MP_DATABASE_WEBHOOK_URL` | Session pooler URL using `marketpulse_webhook.project-ref` |
| `MP_DATABASE_DIRECT_URL` | Session pooler URL using `postgres.project-ref` (owner/migration connection) |
| `MP_AUTO_MIGRATE` | `true` (already set in blueprint) |
| `MP_WORKER_INPROCESS` | `true` (already set in blueprint) |
| `MP_CREDENTIALS_KEY` | Generate a Fernet key; see command below |
| `MP_CORS_ORIGINS` | Exact frontend URL, e.g. `https://marketpulse-frontend.onrender.com` |
| `MP_PUBLIC_BASE_URL` | API URL, e.g. `https://marketpulse-api.onrender.com` |
| `MP_LLM_API_KEY` | Optional Groq key; leave unset for deterministic fallback |

For each database URL, use the Supabase Session pooler host, port `5432`, database `postgres`, and the appropriate role username with your project reference. URL-encode special characters in passwords (`@` becomes `%40`, for example). Include `?sslmode=require`.

Generate `MP_CREDENTIALS_KEY` locally from the backend directory:

```powershell
uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

The API service's `MP_CORS_ORIGINS` must exactly match the deployed frontend origin, with no trailing slash.

## 5. Frontend environment

On the Render static site, set:

`VITE_API_BASE_URL=https://YOUR-API-SERVICE.onrender.com`

Replace the hostname with the actual API URL shown by Render.

## 6. What happens on first deployment

The API runs Alembic migrations using `MP_DATABASE_DIRECT_URL` before accepting requests. The API then starts the thread-mode worker inside the same web service. Do not configure Redis for this free-tier mode.

After deployment:
1. Open the frontend URL.
2. Register the NexaTech owner account.
3. Check the Overview and Monitoring pages.
4. Run a small manual workflow and verify its status changes.
5. Confirm the API health endpoint returns HTTP 200: `/api/v1/health/live`.

## 7. Free-tier limitations

- Render Free web services sleep after inactivity; the first visitor may wait for a cold start.
- The worker pauses while the API service sleeps and resumes when it wakes.
- Render's local filesystem is ephemeral. Evidence metadata and structured observations remain in PostgreSQL, but local evidence file bytes may be lost after redeploy/restart. Configure the existing S3-compatible storage adapter (for example, Cloudflare R2) if durable evidence bytes are required.
- Supabase Free has usage and inactivity limits. This is a portfolio demonstration deployment, not a production uptime guarantee.
- No live market observation should be presented as current unless the source was actually collected and timestamped. Seed/demo records must remain labelled as demonstration data.

## 8. Troubleshooting

- `redis_url is required`: confirm `MP_WORKER_INPROCESS=true` and remove `MP_REDIS_URL`.
- Database authentication failure: check that each Supabase pooler username is `role.project-ref`, the password is URL-encoded, the port is `5432`, and `sslmode=require` is present.
- Migration failure: inspect the Render API logs. Confirm `MP_DATABASE_DIRECT_URL` uses the Supabase `postgres.project-ref` Session pooler login.
- CORS failure: set `MP_CORS_ORIGINS` to the exact frontend origin.

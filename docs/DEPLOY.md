# Deploying to a sandbox backed by Neon

The service is a single container. Any container host works; the steps below
use Render because it builds straight from the Dockerfile, but the same
commands apply to Fly.io, Railway or a VM running `docker run`.

## 1. Neon project

1. Create a Neon project (the default branch is `main`, database `neondb`).
2. From **Connect** copy two connection strings:
   - pooled (host contains `-pooler`) as `DATABASE_URL`
   - direct (no `-pooler`) as `MIGRATION_DATABASE_URL`
3. Put both in `.env` (git-ignored). Load it in Git Bash with
   `set -a; . ./.env; set +a`, or in PowerShell with `. .\scripts\env.ps1`.
   For containers, pass the file directly: `docker run --env-file .env ...`.
   Don't use `-e DATABASE_URL=$env:DATABASE_URL`: depending on the shell, the
   container receives the literal text instead of the URL. The app now refuses
   to start in that case.

## 2. Migration rehearsal on a Neon branch

```bash
npm i -g neonctl && neonctl auth
export NEON_PROJECT_ID=<id from: neonctl projects list>
./scripts/rehearse_migration.sh
```

The script creates `rehearsal-<timestamp>` from `main`, shows the migration
status, applies the migrations, runs the runner again to prove it does
nothing the second time, prints the table counts and deletes the branch.
Save the output as evidence.

Without neonctl, the same thing can be done in the Neon console (Branches,
then Create branch), running
`python -m app.migrate --database-url "<branch direct url>"` and deleting the
branch afterwards.

## 3. Migrate main and create credentials

```bash
python -m app.migrate --status         # uses MIGRATION_DATABASE_URL (direct)
python -m app.migrate
python -m scripts.create_credentials   # writes .secrets/demo_tokens.json
```

## 4. Build and deploy the container

Local check of the exact image first:

```bash
docker build -t procurement-evidence:$(git rev-parse --short HEAD) .
docker run --rm -p 8000:8000 --env-file .env procurement-evidence:$(git rev-parse --short HEAD)
```

Render:

1. Push the repo to a private GitHub repo.
2. New, then Blueprint, then pick the repo (`render.yaml` is picked up), or
   New, then Web Service, then Docker.
3. Set `DATABASE_URL` to the pooled Neon URL in Environment. Nothing else is
   secret.
4. The health check path is `/readyz`. It returns 503 until the database is
   reachable and the schema is at the latest migration, so a release built
   against an unmigrated database is never marked live.

Migrations are not run on container start. Run step 3 before deploying a
release that needs a new migration.

## 5. Smoke check against the deployed service

```bash
python -m scripts.smoke --base-url https://<service>.onrender.com
python -m scripts.replay fixtures/events.jsonl --base-url https://<service>.onrender.com --results replay_results.jsonl
python -m scripts.smoke --base-url https://<service>.onrender.com --supplier "Kite Bearings"
```

`/readyz` returning `schema_version` means the deployed app ran a query on
Neon. The answers part proves it reads documents back. To show it is really
Neon, also run in the Neon SQL editor:

```sql
SELECT company_id, document_id, revision, withdrawn, visibility FROM documents ORDER BY 1, 2;
SELECT outcome, count(*) FROM feed_events GROUP BY 1;
```

## 6. Stopping a bad release without losing ingested records

All ingested data lives in Neon, not in the container, so replacing the
container never loses records.

1. Roll the app back: on Render use Rollback on the last good deploy (or
   `docker run` the previous image tag). Migrations are additive only (new
   tables, columns and indexes, never dropping or renaming in the same
   release), so the previous image still runs on the newer schema.
2. If the bad release was writing wrong state, pause the feed first instead
   of guessing:
   `UPDATE api_credentials SET disabled_at = now() WHERE role = 'feed';`
   The feed then gets 401 and retries later. Readers keep working. Because
   event handling is idempotent, the upstream can resend everything once the
   feed is re-enabled (`disabled_at = NULL`) and nothing is applied twice.
3. Do not restore `main` to an earlier point in time; that throws away events
   received since then. To investigate, create a Neon branch at a timestamp
   before the release and compare it with `main`.

## 7. Sharing the live demo with reviewers

1. **Give the demo its own Neon branch.** In the Neon console, create a
   branch `demo` from `main`. It copies the data and the credentials, so
   the existing demo tokens keep working. Point the Render service's
   `DATABASE_URL` at the branch's **pooled** URL. Reviewers then can't touch
   `main`, and if the demo data gets messy you can delete the branch and
   create it again.
2. **Make a one-click link** that loads the demo keys into the browser:
   ```bash
   python -m scripts.demo_link --base-url https://<service>.onrender.com
   ```
   The keys are in the part after `#`, which browsers never send to the
   server. The page saves them and removes them from the address bar. Send
   the link privately (for example in the submission email), not in the
   README. Anyone with the link can use the demo identities.
3. **Check it in a private browser window:** open the link, send a contract
   in the playground, and check that the four answer cards update.
4. **Before a live session,** open the URL about 2 minutes early: the free
   plan sleeps after 15 minutes idle, and the first request wakes both
   Render and Neon. A paid instance, or an uptime monitor hitting `/healthz`
   (which doesn't touch the database), avoids that.
5. **Afterwards,** rotate the demo credentials with
   `python -m scripts.create_credentials` against the demo branch, so old
   links stop working.

## Fallback if the demo host is offline

```bash
docker compose up -d db
docker compose --profile tools run --rm migrate
DATABASE_URL=postgresql://procurement:localdev@localhost:5433/procurement python -m scripts.create_credentials
docker compose up -d --build api
python -m scripts.replay fixtures/events.jsonl
python -m scripts.smoke --base-url http://localhost:8000
```

Or run the same container on a laptop against Neon:
`docker run --rm -p 8000:8000 --env-file .env procurement-evidence:<tag>`.

## 8. Public sandbox (no keys needed for visitors)

So reviewers can open the live URL and play straight away, the server can hand
the playground the keys of two **sandbox companies** (`sandbox_alder`,
`sandbox_birch`). They are separate companies, so they hold none of the pilot
data, and the real Alder and Birch keys are never given out.

```powershell
. .\scripts\env.ps1                                   # loads DATABASE_URL from .env
python -m scripts.create_credentials --sandbox        # writes .secrets/playground_tokens.json
```

Copy the contents of `.secrets/playground_tokens.json` into a Vercel environment
variable named `PLAYGROUND_KEYS`, then redeploy. `GET /playground-keys` serves
them; without the variable it returns 404 and the page asks for keys as before.
Anyone with the URL can write to the sandbox companies, which is the point.
To shut it down, remove the variable, or rotate with
`python -m scripts.create_credentials --sandbox --rotate`.

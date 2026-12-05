# Hosting

CertiGuard is one Docker container: the API, the web console, the OCR engine and SQLite. It needs one persistent volume for `/data`.

**Before hosting publicly:** set `SECRET_KEY` and `ADMIN_PASSWORD`, set `DEMO_USERS=false`, and make sure the site is served over HTTPS (every option below does this for you).

## Local or on any server with Docker

```bash
cp .env.example .env     # edit SECRET_KEY, ADMIN_PASSWORD
docker compose up -d --build
docker compose logs -f
```

The app listens on port 8000. To put it behind a domain with automatic HTTPS, run [Caddy](https://caddyserver.com) on the same machine:

```
certiguard.example.com {
    reverse_proxy localhost:8000
}
```

Backups: copy the `certiguard-data` volume (`docker run --rm -v certiguard-data:/d -v $PWD:/b alpine tar czf /b/backup.tgz /d`).

## Render (free tier works for a demo)

1. Push this folder to a GitHub repository (the `demo_data/` folder is git-ignored. Keep it that way, it holds real students' certificates).
2. Render → **New → Web Service** → connect the repo → Runtime **Docker**.
3. Environment: `SECRET_KEY`, `ADMIN_PASSWORD`, `DEMO_USERS` (true for the demo).
4. For data that survives restarts, add a **Disk** mounted at `/data` (paid plans). On the free plan the data resets when the service sleeps, so re-run the seed script before demoing.
5. Render sets `$PORT`; the container already listens on it.

## Railway

**New project → Deploy from GitHub repo** → it detects the Dockerfile. Add a **Volume** mounted at `/data` and the same environment variables. Railway also sets `$PORT`.

## Fly.io

```bash
fly launch --no-deploy            # accept the Dockerfile
fly volumes create certiguard_data --size 1
# in fly.toml:  [mounts] source = "certiguard_data"  destination = "/data"
fly secrets set SECRET_KEY=... ADMIN_PASSWORD=...
fly deploy
```

## Loading the demo data into a hosted instance

From your laptop (the script talks to the API over HTTPS):

```bash
pip install httpx
python scripts/seed_demo.py --url https://your-app.onrender.com --data ./demo_data \
       --admin-password "$ADMIN_PASSWORD"
```

## Sizing

| Load | Suggested |
|---|---|
| Demo / one department | 1 vCPU, 1 GB RAM, `WORKERS=1` |
| A college | 2–4 vCPU, 2–4 GB RAM, `WORKERS` = number of cores |

Each check takes about 1.5–3 s of CPU (OCR and alignment). Batches run in the background, so a slow host is still usable, just slower.

## Separate frontend

If your team builds its own frontend on another domain (e.g. Vercel), set `CORS_ORIGINS=https://your-frontend.vercel.app` and call the same `/api` endpoints. The OpenAPI spec at `/openapi.json` can generate a typed client.

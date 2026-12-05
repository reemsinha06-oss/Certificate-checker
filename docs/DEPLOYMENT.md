# Hosting

CertiGuard is one Docker container: the API, the web console, the OCR engine and SQLite. It needs one persistent volume for `/data`.

**Before hosting publicly:** set `SECRET_KEY` and `ADMIN_PASSWORD`, set `DEMO_USERS=false`, and make sure the site is served over HTTPS (every option below does this for you).

## A public link from your own computer (free, 2 minutes)

```bash
./scripts/go_live.sh          # on a Mac you can also double-click "Go Live.command" in Finder
```

This is how the hackathon demo is hosted. The script:

1. writes `.env.live` with **new passwords and an access code** (the passwords in this README must not work on a public site; `.env.live` is git-ignored),
2. starts CertiGuard plus a [Cloudflare quick tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/) container, which gives the computer a public `https://….trycloudflare.com` address (no account needed),
3. loads the demo data if the app is empty and makes it **read-only for everyone but the admin**, so a visitor cannot delete the demo for the next person (they can still try deleting on their own batches and events),
4. switches **Privacy mode on by default**, and prints the judges' link: `https://….trycloudflare.com/?code=…`. Only visitors who come through that link see the demo-account list; the plain address shows a normal login page.

The link works while the computer is on, awake and online (the script keeps a Mac awake while its window is open). `./scripts/go_offline.sh` switches the link off; running `go_live.sh` again gives a new address. Big uploads are sent in parts of at most 25 files / 40 MB, so the tunnel's request limits are never hit.

**Why not Vercel?** Vercel runs short-lived serverless functions. CertiGuard needs Tesseract OCR installed on the machine, a database and files that persist between requests (fingerprints, uploads, evidence images), and background threads that check a batch after the upload request has returned. None of that survives on a serverless platform, so it needs a host that runs a Docker container: your own computer (above), or a paid container host below for an always-on site.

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

## Render

1. Push this folder to a GitHub repository (the `demo_data/` folder is git-ignored. Keep it that way, it holds real students' certificates).
2. Render → **New → Web Service** → connect the repo → Runtime **Docker**.
3. Environment: `SECRET_KEY`, `ADMIN_PASSWORD`, `DEMO_USERS` (true for the demo).
4. For data that survives restarts, add a **Disk** mounted at `/data` (paid plans). The free plan (0.1 CPU, 512 MB) is too small for the OCR and image checks, and it deletes all data whenever the service sleeps after 15 idle minutes, so use at least a 1 CPU / 2 GB plan.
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

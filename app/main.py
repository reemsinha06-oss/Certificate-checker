"""CertiGuard - certificate authenticity checker for college clubs, teachers and proctors.

Run locally:   uvicorn app.main:app --reload
Docs:          http://localhost:8000/docs  (interactive)   /redoc   /guide (project docs)
"""
from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

import markdown
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html, get_swagger_ui_oauth2_redirect_html
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from . import db, services
from .config import settings
from .routers import admin, auth, events, verify
from .security import ensure_admin_and_demo_users

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
VERSION = "1.2.0"

DESCRIPTION = """
**CertiGuard** flags fake or edited participation certificates.

* **Club heads** register each event once and upload a few *genuine* certificates.
  The app learns the event's fingerprint from them: the fixed design, where the
  name goes and how it is lettered, the expected wording, and the file metadata
  that the club's design tool leaves behind.
* **Teachers, HODs and proctors** upload everything a class handed in. Each file is
  matched to its event and checked; the suspicious ones float to the top with
  evidence images and plain-English reasons.

### Try it here
1. Click **Authorize** (top right) and log in, e.g. `teacher` / `teacher123`
   (club head: `clubhead` / `club123`, admin: `admin` / `admin123` unless changed).
2. `GET /api/events` lists the registered events.
3. `POST /api/verify/batch` with a few certificates, then poll
   `GET /api/verify/batches/{id}`.

### What is checked
| Layer | Examples of what it catches |
|---|---|
| File metadata | re-saved in iLovePDF / a PDF editor / a Python script, extra fonts, extra save layers, PDF title naming another student, AI-image Content Credentials (C2PA) |
| Fixed design | logos, wording, signatures that differ from every genuine copy; AI-recreated designs |
| Wording | a date or number changed at the exact spot genuine copies print it |
| Name field | different font, size, weight, colour or position; a pasted box behind the name; different words around the name |
| Identity | name/USN on the certificate vs. the student who handed it in; the same file handed in twice |
| QR | signed event QR codes for future certificates; forged QR codes |

Flags are **evidence for a human to review, not proof of cheating**.
Full write-up: [/guide](/guide).
"""

TAGS = [
    {"name": "1. Log in", "description": "Get a bearer token. Accounts are created by an admin only."},
    {"name": "2. Events & genuine samples (club heads)",
     "description": "Register events and upload genuine certificates; inspect what was learned."},
    {"name": "3. Check certificates (teachers, HODs, proctors)",
     "description": "Upload a class's certificates and read the findings."},
    {"name": "5. Accounts (admin)", "description": "Create club-head, teacher, HOD and proctor accounts."},
    {"name": "System", "description": "Health check."},
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init()
    ensure_admin_and_demo_users()
    n = services.load_all_events()
    logging.getLogger("certiguard").info("Loaded %d event fingerprint(s) from %s", n, settings.data_dir)
    yield


app = FastAPI(title="CertiGuard API", version=VERSION, description=DESCRIPTION, openapi_tags=TAGS,
              lifespan=lifespan, docs_url=None, redoc_url=None)
if settings.cors_origins:
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"],
                       allow_headers=["*"], allow_credentials=True)

app.include_router(auth.router)
app.include_router(events.router)
app.include_router(verify.router)
app.include_router(admin.router)


@app.get("/api/health", tags=["System"], summary="Liveness check")
def health():
    return {"status": "ok", "version": VERSION, "events_loaded": len(services.engine._fps),
            "llm_explanations": settings.llm_provider != "none" and bool(settings.llm_api_key),
            "privacy_default": settings.privacy_default}


# ------------------------------------------------------------------ web pages
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# API docs are served from local copies of Swagger UI / ReDoc, so they work offline
@app.get("/docs", include_in_schema=False)
def swagger_ui():
    return get_swagger_ui_html(
        openapi_url=app.openapi_url, title="CertiGuard API - interactive docs",
        swagger_js_url="/static/vendor/swagger-ui-bundle.js", swagger_css_url="/static/vendor/swagger-ui.css",
        swagger_favicon_url="/static/vendor/favicon-32x32.png", oauth2_redirect_url="/docs/oauth2-redirect",
        swagger_ui_parameters={"persistAuthorization": True, "docExpansion": "none", "tryItOutEnabled": True})


@app.get("/docs/oauth2-redirect", include_in_schema=False)
def swagger_redirect():
    return get_swagger_ui_oauth2_redirect_html()


@app.get("/redoc", include_in_schema=False)
def redoc():
    return get_redoc_html(openapi_url=app.openapi_url, title="CertiGuard API reference",
                          redoc_js_url="/static/vendor/redoc.standalone.js",
                          redoc_favicon_url="/static/vendor/favicon-32x32.png", with_google_fonts=False)


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html")


GUIDE_PAGES = {
    "": ("README.md", "Overview"),
    "architecture": ("docs/ARCHITECTURE.md", "Architecture"),
    "detection": ("docs/DETECTION.md", "How detection works"),
    "api": ("docs/API.md", "API guide"),
    "deployment": ("docs/DEPLOYMENT.md", "Hosting"),
    "demo": ("docs/DEMO.md", "Demo script"),
}


@app.get("/guide", include_in_schema=False)
@app.get("/guide/{page}", include_in_schema=False)
def guide(page: str = ""):
    """Project documentation rendered as web pages (Mermaid diagrams included)."""
    if page not in GUIDE_PAGES:
        raise HTTPException(404, "No such page")
    path, title = GUIDE_PAGES[page]
    src = (ROOT / path).read_text(encoding="utf-8")
    src = re.sub(r"```mermaid\n(.*?)```", lambda m: f'<pre class="mermaid">{m.group(1)}</pre>', src, flags=re.S)
    src = re.sub(r"\]\((?:\./)?docs/([A-Z]+)\.md\)", lambda m: f"](/guide/{m.group(1).lower()})", src)
    src = re.sub(r"\]\((?:\./)?([A-Z]+)\.md\)", lambda m: f"](/guide/{m.group(1).lower()})", src)
    src = src.replace("](../README.md)", "](/guide)")
    body = markdown.markdown(src, extensions=["tables", "fenced_code", "toc"])
    nav = " ".join(f'<a href="/guide/{k}">{t}</a>' for k, (_, t) in GUIDE_PAGES.items())
    return HTMLResponse(f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{title} - CertiGuard</title>
<link rel="stylesheet" href="/static/guide.css"></head><body>
<header><a class="brand" href="/">CertiGuard</a><nav>{nav} <a href="/docs">API docs</a></nav></header>
<main>{body}</main>
<script src="/static/vendor/mermaid.min.js"></script>
<script>mermaid.initialize({{startOnLoad:true, theme:'neutral'}});</script></body></html>""")

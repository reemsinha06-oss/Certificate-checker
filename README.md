# 🛡️ CertiGuard

[![CI](https://github.com/reemsinha06-oss/Certificate-checker/actions/workflows/ci.yml/badge.svg)](https://github.com/reemsinha06-oss/Certificate-checker/actions/workflows/ci.yml)

**Catches fake and edited participation certificates before they turn into activity points or attendance.**

Club heads upload a few genuine certificates for each event. Teachers, HODs and proctors upload everything a class handed in, in one go. CertiGuard matches every file to its event, checks it against what the genuine ones look like, and puts the suspicious ones on top, with an evidence image and a plain-English reason for each flag.

> Built for **Neural Nexus 2026** (BMSCE ACM Student Chapter) · Track: Cybersecurity & Digital Trust · PS 04 *Digital Identity & Document Authenticity Checker*

---

## The problem

Students submit certificates to claim **AICTE activity points** and **attendance for event days**. Checking them is manual: a proctor gets dozens of PDFs and screenshots from many clubs and has no way to tell a genuine certificate from one where a friend's name was swapped out, a date was changed, or the whole thing was generated with an AI image tool.

Attendance lists don't settle it either. "I was there, you missed me" is hard to disprove at a big event. CertiGuard looks instead for **evidence inside the file itself**: things a student cannot easily argue with.

## How it works

```mermaid
flowchart LR
    subgraph Club["Club head (once per event)"]
        S[Upload 2-4 genuine certificates] --> F[Learn the event's fingerprint]
    end
    subgraph Teacher["Teacher / HOD / proctor"]
        B[Upload a whole class's certificates] --> M{Which event?}
    end
    F --> M
    M -->|matched| C[Compare with the fingerprint]
    M -->|no match| U[Event not registered]
    C --> R[Risk score + verdict + evidence image]
    U --> R
```

**The fingerprint** is learned by lining the genuine samples up and comparing them with each other. No neural network is involved: with three genuine samples and no fakes, training one would not generalise. What it learns:

* **Fixed design.** Everything identical on every genuine copy: logos, wording, dates, signatures, layout.
* **Name fields.** Where names and USNs go and how they are lettered: font, size, stroke, colour, position, and the words around them.
* **Expected wording**, read with OCR, including *where* each word sits.
* **Metadata profile.** Which software made the files, which fonts they embed, page size, title pattern, text layer.

Everything learned is stored as plain PNG and JSON files and can be inspected (`GET /api/events/{id}/fingerprint`).

## What it catches

| Check | Example of what it flags | Typical weight |
|---|---|---|
| **AI provenance** | PNG carries C2PA Content Credentials: *made with ChatGPT (gpt-image)* | 60 |
| **PDF title names someone else** | The club's mail-merge stores each recipient's name in the PDF title; the edited copy still names the original student | 45 |
| **Foreign font / mixed font subsets** | Name retyped in Tinos or ScriptCert, a font the club's file never used; fonts embedded by two programs | 35 / 30 |
| **Edited with a tool** | Producer says pypdf, Smallpdf, Sejda, Acrobat… | 35 |
| **Edited after saving** | PDF has 2+ save layers (incremental update) | 30 |
| **Date or number changed** | "16th" printed exactly where every genuine copy prints "14th" | 40 |
| **Design differs** | Logo, signature or wording region differs from every genuine copy; whole design recreated | 30–55 |
| **Name lettering differs** | Different font, size, weight, colour or position; box pasted behind the name; different words around the name | 20–40 |
| **Re-processed / flattened / wiped** | Re-saved in iLovePDF, text turned into a picture, metadata stripped | 10–20 |
| **Identity** | Certificate made out to someone other than the student who handed it in; same file handed in twice | 40–45 |
| **Signed QR codes** | Future certificates carry a signed event QR; a made-up QR is caught instantly | 60 |

Flags combine like independent evidence: `risk = 1 − Π(1 − weightᵢ/100)`.
**≥ 60** *likely edited or fake* · **30–59** *needs a closer look* · **< 30** *matches the genuine certificates* · no event match → *event not registered*.

> **A flag is evidence for a human to review, never proof of cheating.** The app tells the teacher *what* to ask the student or the club about.

Details of every check: [docs/DETECTION.md](docs/DETECTION.md).

## Quick start

### With Docker (recommended)

```bash
cp .env.example .env            # change SECRET_KEY and ADMIN_PASSWORD before hosting publicly
docker compose up --build
```

Open **http://localhost:8000**.

| Page | What it is |
|---|---|
| `/` | Web console (log in, check certificates, manage events) |
| `/docs` | Interactive API documentation (Swagger). Click **Authorize** to try any endpoint |
| `/redoc` | API reference |
| `/guide` | This documentation, rendered with diagrams |

### Public link for others (free)

```bash
./scripts/go_live.sh          # Mac: or double-click "Go Live.command"
```

Runs the app on your computer and gives it a public `https://` address through a Cloudflare tunnel, with new passwords, read-only demo data and Privacy mode on. It prints a link for judges that lists the demo accounts. Details and the always-on alternatives: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

### Without Docker

Needs Python 3.11+ and Tesseract OCR (`sudo apt install tesseract-ocr` / `brew install tesseract`).

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload
```

### Demo accounts

The login page lists every demo account with a **use** button, so nobody has to type them.

| Role | Username | Password |
|---|---|---|
| Teacher | `teacher` | `teacher123` |
| HOD | `hod` | `hod123` |
| Proctor | `proctor` | `proctor123` |
| Admin | `admin` | `admin123` (shown only while `ADMIN_PASSWORD` is the default) |
| Club heads (after loading the demo data) | `acm.head`, `embs.head`, `leosatva.head`, `pes.head`, `oscode.head`, `gradient.head`, `inksanity.head`, `mountaineering.head` | `club12345` |

There is one club-head account per club, named `<club>.head`. An admin can add more on the **Accounts** page and tick *List it under "Demo accounts"* to show them on the login page too. Turn all demo accounts off with `DEMO_USERS=false`.

### Load demo data

`scripts/seed_demo.py` drives the API like a real client. It creates a club-head account per club (`<club>.head` / `club12345`), registers the events, uploads the genuine samples (which builds each fingerprint), then checks a whole class batch as the teacher. Add `--by-certificate` to register the events the way the web page does, from the certificates alone:

```bash
python scripts/seed_demo.py --url http://localhost:8000 --data ./demo_data
# inside Docker (compose mounts ./demo_data at /demo_data):
docker compose exec certiguard python scripts/seed_demo.py --data /demo_data
```

The demo data folder is not part of this repository, because it contains real students' certificates. Format: [docs/DEMO.md](docs/DEMO.md).

## Results on our test set

13 events were registered from genuine certificates of several BMSCE clubs, and 24 certificates collected from one class were checked in **about 25 seconds**:

| Verdict | Count | What drove it |
|---|---|---|
| Likely edited or fake | 5 | ChatGPT Content Credentials · PDF title naming another student plus foreign font · pypdf plus foreign font · a date changed plus iLovePDF · an extra save layer plus a PDF-editor font |
| Needs a closer look | 8 | flattened copies with wiped metadata and a different name font · different wording around the name · a low-resolution copy re-saved in iLovePDF |
| Matches genuine | 7 | all genuine PDFs and screenshots we held back from training passed |
| Event not registered | 4 | outside events (another college, blood donation, Onam) |

The genuine certificates we held back all passed, so there were no false alarms on them. The verdicts on the suspected fakes are the app's assessment and have **not** been confirmed with the clubs.

## Using it

* **Club heads** register an event by attaching a genuine certificate. Nothing to type: the app reads the event's name and date off the certificate and learns its design. More certificates of the same event (different people, Participant and Winner) make it more accurate; a certificate of an event that is already registered is simply added to it. A wrongly read name can be fixed with **Edit**.
* **Teachers, HODs and proctors** drop in everything a class handed in: 75 or more files at once, whole folders (one per student is fine, the folder name is taken as the student's name), or a `.zip` such as Google Classroom's *Download all*. Choosing files again adds to the list.
* A batch can be edited afterwards: **+ Add certificates** for late submissions, **✕** on a row to remove one, **Rename**, **Delete batch**. Duplicate checks re-run after every change.
* **Privacy mode** (top bar) wipes out names on every evidence image and hides student names, for projecting.

## API in 30 seconds

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/auth/login -H 'Content-Type: application/json' \
  -d '{"username":"teacher","password":"teacher123"}' | python -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

curl -s -X POST localhost:8000/api/verify/batch -H "Authorization: Bearer $TOKEN" \
  -F files=@cert1.pdf -F files=@cert2.jpg -F files=@class.zip -F roster=@roster.csv   # -> {"id": 1, ...}

curl -s localhost:8000/api/verify/batches/1 -H "Authorization: Bearer $TOKEN"   # progress + results
```

Full guide: [docs/API.md](docs/API.md) · Live: `/docs`.

## Project structure

```
app/
  main.py            FastAPI app, OpenAPI docs, /guide pages
  config.py db.py security.py schemas.py services.py
  routers/           auth, events (club heads), verify (teachers), admin
  engine/            the detection engine (no web code)
    ingest.py        PDF/image -> normalised page, text layer, OCR, metadata
    metadata.py      metadata forensics (tools, fonts, save layers, title, EXIF, C2PA)
    fingerprint.py   learn an event from genuine samples
    match.py         which event is this certificate from?
    align.py         SIFT + RANSAC homography alignment
    compare.py       design / wording / name-field checks
    visual.py        pixel-difference and lettering measurements
    verdict.py       risk score, verdict, optional LLM explanation
    evidence.py      side-by-side evidence images
    qrcodes.py       signed event QR codes
    pipeline.py      the whole verification flow
  static/            web console (plain HTML/CSS/JS)
docs/                architecture, detection, API, deployment, demo script
scripts/seed_demo.py load demo data through the API
tests/               engine and API tests (pytest)
Dockerfile  docker-compose.yml  .env.example
```

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SECRET_KEY` | random, saved in data dir | Signs login tokens and QR codes |
| `ADMIN_USERNAME` / `ADMIN_PASSWORD` | `admin` / `admin123` | First admin account |
| `DEMO_USERS` | `true` | Create the demo teacher/HOD/proctor/club-head accounts |
| `DATA_DIR` | `./data` (`/data` in Docker) | Database, samples, fingerprints, evidence |
| `WORKERS` | `2` | Certificates checked in parallel |
| `MAX_UPLOAD_MB` | `15` | Per-file limit |
| `LLM_PROVIDER` / `LLM_API_KEY` / `LLM_MODEL` | `none` | Optional: an LLM rewrites each result as a two-sentence note for the teacher (`anthropic` or any `openai`-compatible endpoint via `LLM_BASE_URL`) |
| `CORS_ORIGINS` | empty | Only if a separate frontend on another domain calls the API |

Hosting on Render, Railway, Fly.io or a VPS: [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Version control and automation

* **Checks on every push.** Each push and pull request runs the test suite and builds and starts the Docker image on GitHub ([Actions tab](https://github.com/reemsinha06-oss/Certificate-checker/actions)). A green tick on a commit means it works; a red cross means something broke. Open the run to see what.
* **Autosave.** Run `bash scripts/autosave.sh` in a spare Terminal tab. Every 5 minutes it commits whatever changed, pulls teammates' work and pushes, so nothing is lost. Stop it with Ctrl+C. Private files (`demo_data/`, `data/`, `.env`, `*.zip`) are never committed.
* **By hand:**
  ```bash
  git pull                              # get teammates' latest work first
  git add -A && git commit -m "what changed"
  git push
  ```
* **First time on a laptop:** `git clone https://github.com/reemsinha06-oss/Certificate-checker.git`, then put the private `demo_data` folder inside it.

## Limitations and ethics

* **Not proof.** A flag says "this differs from the genuine certificates the club uploaded". Clubs sometimes reissue certificates with a new template or by hand, so a teacher must confirm with the club before acting.
* **Only as good as the samples.** Clubs should upload one genuine sample of every variant (Participant/Winner, every batch).
* **A perfect name swap can pass.** If someone retypes a name in exactly the same font, size and position and strips the metadata, design checks cannot see it. Signed **per-certificate QR codes** close this gap and are the next step (event-level signed QRs already work).
* **Privacy.** Certificates contain names and USNs. Data stays on your server; *Privacy mode* blurs names for projecting; nothing is sent anywhere unless you turn on the optional LLM.

## Roadmap

1. Per-certificate signed QR codes generated by the app when clubs issue certificates.
2. Integration with the college ERP / Google Classroom to pull submissions automatically.
3. Phone-photo support (perspective-corrected alignment of photographed prints).
4. Club dashboard: how many of its certificates were checked, and how many were flagged.

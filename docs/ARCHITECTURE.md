# Architecture

## Components

```mermaid
flowchart LR
    subgraph Browser
        UI[Web console<br/>static HTML/JS]
        SW[Swagger UI /docs]
    end
    subgraph Container["Docker container"]
        API[FastAPI app<br/>routers: auth, events,<br/>verify, admin]
        SVC[services.py<br/>batches, samples,<br/>thread pool]
        ENG[engine/<br/>detection engine]
        TES[(Tesseract OCR)]
    end
    subgraph Volume["/data volume"]
        DB[(SQLite<br/>certiguard.db)]
        FS[samples/ fingerprints/<br/>uploads/ evidence/]
    end
    LLM[(Optional LLM API)]
    UI -->|HTTPS + bearer token| API
    SW --> API
    API --> SVC --> ENG
    ENG --> TES
    SVC --> DB
    SVC --> FS
    ENG -.->|structured findings only,<br/>if enabled| LLM
```

* **Web layer** (`app/main.py`, `app/routers/`): FastAPI, OpenAPI docs, role checks, file uploads.
* **Services** (`app/services.py`): stores uploads, (re)builds fingerprints, runs batches in a background thread pool (`WORKERS` files in parallel) and writes progress to SQLite as each file finishes.
* **Engine** (`app/engine/`): pure Python with no web or database code, so it can be tested and reused on its own (`from app.engine.pipeline import Engine`).
* **Storage**: one SQLite file plus folders, all under `DATA_DIR` (a Docker volume). No separate database server.

## Request flows

### Club head registers an event

```mermaid
sequenceDiagram
    participant C as Club head
    participant A as API
    participant E as Engine
    participant D as Data dir
    C->>A: POST /api/events/from-certificates (genuine files only)
    A->>E: same design + name as a registered event?
    E-->>A: no: read event name + date off the certificate
    A->>A: create event (or add to the matching one)
    A->>D: save files as samples/{id}/{sha256}.pdf
    A->>E: build fingerprint
    E->>E: align samples, find name fields,<br/>learn wording, lettering, metadata
    E->>D: fingerprints/{id}/reference.png, variable_mask.png, fingerprint.json, preview.png
    A->>A: manifest SHA-256 over all samples
    A-->>C: events (status: ready, summary) + what happened to each file
```

### Teacher checks a class

```mermaid
sequenceDiagram
    participant T as Teacher
    participant A as API
    participant P as Thread pool
    participant E as Engine
    T->>A: POST /api/verify/batch (files, folders or .zip + roster.csv)
    A->>P: queue batch
    A-->>T: 202 {id, status: queued}
    loop every file (WORKERS in parallel)
        P->>E: ingest -> identify event -> compare -> metadata -> identity
        E-->>P: result + evidence images
        P->>A: save result, done += 1
    end
    P->>P: cross-file duplicate checks, final scores
    T->>A: GET /api/verify/batches/{id} (poll)
    A-->>T: progress + results, most suspicious first
    T->>A: GET /api/verify/results/{rid}/evidence.png
```

## Data model

```mermaid
erDiagram
    USERS ||--o{ EVENTS : creates
    USERS ||--o{ BATCHES : runs
    EVENTS ||--o{ SAMPLES : "genuine certificates"
    BATCHES ||--o{ RESULTS : contains
    EVENTS ||--o{ RESULTS : "matched to"
    USERS { int id string username string role string club }
    EVENTS { int id string name string club string status string manifest_sha256 json summary }
    SAMPLES { int id int event_id string sha256 string path string recipient_name }
    BATCHES { int id string label string status int total int done }
    RESULTS { int id int batch_id string filename string verdict int risk json data }
```

The full per-certificate findings (`results.data`) are stored as JSON, so the UI and the CSV export show exactly what the engine produced.

## Security

* **No public sign-up.** Only an admin creates accounts, so a student cannot register a fake club and approve their own certificate.
* **Roles**: `club_head` can only manage events of their own club; `teacher`/`proctor` see their own batches; `hod`/`admin` see all.
* Passwords are PBKDF2-SHA256 (200k iterations). Tokens are HMAC-SHA256 signed and expire after `TOKEN_HOURS`.
* Genuine samples are hash-locked (manifest SHA-256 plus an integrity endpoint).
* Event QR codes are HMAC-signed with the server secret.
* Uploads are limited by type and size and stored under hashed names. The app parses files itself and never executes their content.
* Audit log of logins, event changes, sample uploads and batches (`GET /api/users/audit`).
* Images and CSV downloads accept `?token=` so they open in a browser. Use HTTPS when hosting.

## Performance

Measured on 2 CPU cores: learning an event takes 1–4 s; checking one certificate takes about 1.5–3 s (OCR and alignment dominate); a 24-file class batch takes about 25 s with `WORKERS=2`. The engine keeps every fingerprint in memory (a few MB per event).

## Technology

| Piece | Choice | Why |
|---|---|---|
| API | FastAPI + Uvicorn | Typed endpoints and automatic OpenAPI docs to show judges |
| PDF | PyMuPDF | Renders pages, gives text spans with fonts, metadata, XMP, annotations |
| Vision | OpenCV (SIFT, RANSAC, Lab colour), ImageHash | Robust alignment and comparison without training data |
| OCR | Tesseract 5 | Offline, free, good on printed certificates |
| QR | `qrcode` + OpenCV detector | Signed event QR codes |
| Storage | SQLite + files | Zero setup; one Docker volume |
| UI | Plain HTML/CSS/JS | No build step; served by the same container |

# API guide

The live, interactive reference is at **`/docs`** (Swagger UI). Click **Authorize**, log in with a demo account, and every endpoint can be tried from the browser. `/redoc` gives a read-only reference, and `/openapi.json` is the machine-readable spec.

All endpoints are under `/api`. Send the token as `Authorization: Bearer <token>`. Image and CSV links also accept `?token=<token>`, so they can be opened directly in a browser.

## Endpoints

| Method | Path | Who | What |
|---|---|---|---|
| POST | `/api/auth/login` | anyone | JSON `{username, password}` → `{access_token, user}` |
| POST | `/api/auth/token` | anyone | Same, OAuth2 form (used by the Authorize button) |
| GET | `/api/auth/me` | logged in | Current user |
| GET | `/api/auth/demo-accounts` | anyone | Accounts listed on the login page (empty when `DEMO_USERS=false`) |
| GET | `/api/events` | logged in | All registered events with their samples and fingerprint summary |
| POST | `/api/events/from-certificates` | club head, admin | **Register events from genuine certificates alone** (`files`, admins also `club`): the event name and date are read off each certificate; a certificate of an already registered event is added to it. Returns what happened to each file |
| POST | `/api/events` | club head, admin | Register an event by name `{name, event_date, description, club*}` (*admin only) |
| GET | `/api/events/{id}` | logged in | One event |
| PATCH | `/api/events/{id}` | its club head, admin | Rename an event or fix its date `{name, event_date}`; re-seals the hash lock |
| DELETE | `/api/events/{id}` | its club head, admin | Delete event and samples |
| POST | `/api/events/{id}/samples` | its club head, admin | Upload more genuine certificates (`files`, optional `recipients`) → rebuilds the fingerprint |
| DELETE | `/api/events/{id}/samples/{sid}` | its club head, admin | Remove one sample, re-learn |
| GET | `/api/events/{id}/fingerprint` | logged in | Everything learned (JSON) |
| GET | `/api/events/{id}/preview.png` | logged in | Reference design with name fields shaded |
| GET | `/api/events/{id}/qr.png` | logged in | Signed event QR code |
| GET | `/api/events/{id}/integrity` | logged in | Re-hash samples and compare with the manifest |
| POST | `/api/verify/batch` | teacher, HOD, proctor, admin | Upload a class's certificates (`files`: any number, `.zip` files are unpacked; optional `roster`, `label`) → 202 + batch id |
| GET | `/api/verify/batches` | same | Your batches (HOD/admin: all) |
| GET | `/api/verify/batches/{id}` | same | Progress and results, most suspicious first |
| POST | `/api/verify/batches/{id}/files` | its owner, HOD, admin | Add more certificates to a batch (`files`, optional `roster`) → 202 |
| PATCH | `/api/verify/batches/{id}` | its owner, HOD, admin | Rename `{label}` |
| DELETE | `/api/verify/batches/{id}` | its owner, HOD, admin | Delete the batch, its results, uploads and evidence |
| DELETE | `/api/verify/results/{rid}` | its owner, HOD, admin | Remove one certificate from its batch; duplicates are re-checked |
| GET | `/api/verify/batches/{id}/report.csv` | same | Spreadsheet of results |
| GET | `/api/verify/results/{rid}` | same | Full findings for one certificate |
| GET | `/api/verify/results/{rid}/evidence.png` | same | Evidence image (`?private=1` blurs names) |
| GET/POST | `/api/users` | admin | List / create accounts |
| DELETE | `/api/users/{id}` | admin | Delete account |
| GET | `/api/users/audit` | admin | Audit log |
| GET | `/api/health` | anyone | Liveness |

## Walk-through with curl

```bash
BASE=http://localhost:8000
login() { curl -s -X POST $BASE/api/auth/login -H 'Content-Type: application/json' \
  -d "{\"username\":\"$1\",\"password\":\"$2\"}" | python -c 'import sys,json;print(json.load(sys.stdin)["access_token"])'; }

# 1. Club head registers events just by uploading genuine certificates
CLUB=$(login acm.head club12345)
curl -s -X POST $BASE/api/events/from-certificates -H "Authorization: Bearer $CLUB" \
  -F files=@genuine_asha.pdf -F files=@genuine_rahul.pdf
#    -> {"events": [{"id": 1, "name": "ACM Orientation 2026-27", "event_date": "2026-09-24", ...}],
#        "files": [{"file": "genuine_asha.pdf", "action": "created", ...}, ...]}
curl -s -X PATCH $BASE/api/events/1 -H "Authorization: Bearer $CLUB" -H 'Content-Type: application/json' \
  -d '{"name":"ACM Orientation 2026-27"}'                # only if the name was read wrongly

# 2. Teacher checks a class
T=$(login teacher teacher123)
curl -s -X POST $BASE/api/verify/batch -H "Authorization: Bearer $T" \
  -F files=@sub1.pdf -F files=@sub2.jpg -F roster=@roster.csv -F 'label=CSE-DS sem 1'
curl -s $BASE/api/verify/batches/1 -H "Authorization: Bearer $T"
curl -s $BASE/api/verify/results/1 -H "Authorization: Bearer $T"
curl -s -o evidence.png "$BASE/api/verify/results/1/evidence.png?token=$T"

# 3. Edit the batch: late submissions, a wrong file, tidy up
curl -s -X POST $BASE/api/verify/batches/1/files -H "Authorization: Bearer $T" -F files=@late.zip
curl -s -X DELETE $BASE/api/verify/results/7 -H "Authorization: Bearer $T"
curl -s -X DELETE $BASE/api/verify/batches/1 -H "Authorization: Bearer $T"
```

## Roster CSV

Optional. It tells the app who handed in which file, which enables the strong `NAME_MISMATCH` / `USN_MISMATCH` checks. Headers are matched loosely:

```csv
file,student_name,usn
Asha_Rao_ACM.pdf,Asha Rao,1AB23CD001
IMG_2041.jpg,Rahul N,1AB23CD002
```

Without a roster, the student's name is guessed from the file name and mismatches are reported more softly.

## A result (abridged)

```json
{
  "filename": "Example_Certificate.pdf",
  "event_name": "Demo Orientation 2026",
  "match": {"confidence": 1.0, "candidates": [{"event_name": "Demo Orientation 2026", "text": 0.86, "look": 1.0, "geometry": 1.0, "score": 0.96}]},
  "name": "Student Name", "usn": "1AB23CD118T",
  "student_name": "Student Name", "student_source": "roster",
  "verdict": "high_risk", "verdict_label": "Likely edited or fake", "risk": 79,
  "summary": "Likely edited for Student Name (Demo Orientation 2026): file was made for someone else; name typed in a different font; font that genuine copies never use.",
  "flags": [
    {"code": "META_TITLE_OTHER_PERSON", "severity": "high", "weight": 45, "title": "File was made for someone else",
     "detail": "The PDF's internal title is “Another Student”, but the certificate shows “Student Name”…", "category": "metadata", "boxes": []},
    {"code": "NAME_FONT", "severity": "high", "weight": 40, "title": "Name typed in a different font",
     "detail": "“Student Name (1AB 23CD 118 T)” is set in Tinos at 28 pt. Genuine certificates for this event use Cinzel-Regular at 29 pt.", "category": "name", "boxes": [[0.16, 0.46, 0.85, 0.52]]}
  ],
  "alignment": {"method": "identity", "inliers": 0, "quality": 1.0},
  "metadata": {"format": "pdf", "creator": "Google", "title": "Another Student", "fonts": ["MUFUZY+Cinzel-Regular", "Tinos Regular"], "save_layers": 1},
  "explanation": null,
  "evidence_url": "/api/verify/results/42/evidence.png"
}
```

`verdict` is one of `consistent`, `review`, `high_risk`, `unregistered` (or `error` if a file could not be read). Every flag code is explained in [DETECTION.md](DETECTION.md).

## Using the engine without the API

```python
from pathlib import Path
from app.engine.ingest import load
from app.engine.pipeline import Engine

engine = Engine(Path("fp"), secret=b"change-me")
samples = [load(p.read_bytes(), p.name) for p in Path("genuine/acm").glob("*.pdf")]
engine.build(1, "ACM Orientation", samples, recipients=None, info={})
result, evidence_png, evidence_private_png = engine.verify(load(Path("x.pdf").read_bytes(), "x.pdf"),
                                                           student_name="Asha Rao")
print(result["verdict"], result["risk"], [f["title"] for f in result["flags"]])
```

## Bulk uploads

* Any number of files per request (up to 1000; each at most `MAX_UPLOAD_MB`, default 15 MB).
* A `.zip` is unpacked on the server; `__MACOSX` folders, hidden files and anything that is not a PDF or an image are skipped.
* A file inside a folder is named `<folder>_<file>`, so with one folder per student (`Asha Rao/certificate.pdf`) the folder tells the app who handed it in. The web page does the same for folders that are dragged in or chosen with *Choose a folder*.
* Skipped files come back in the response's `warnings`.

## How the event name is read

`app/engine/eventinfo.py` looks for the phrases certificates use, e.g. *"for participating in **TECH QUEST** organized by…"*, *"has participated in “**MedSynapse**”"*, *"for attending **…Orientation 2026-27** held on…"*, and stops at words such as *organised, held, conducted, on, by*. Quoted names win; all-caps names are title-cased (acronyms such as IEEE or ACM stay as they are). The first date on the certificate becomes the event date, including OCR'd superscripts like `4", 5" and 6" November 2026`. When an LLM is configured (`LLM_PROVIDER`), it is asked first and the rules are the fallback.

Before reading the name, each certificate is compared with the events already registered: same design **and** a matching name means it is another sample of that event; same design with a different name (several events of one week often share a template) means a new event.

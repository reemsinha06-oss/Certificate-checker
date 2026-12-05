# Demo script (3 minutes)

> **Privacy first.** The demo certificates belong to real students. Before projecting, switch on **Privacy mode** (top bar), which blurs names on evidence images and hides student names. A flag means "differs from the genuine samples", not "this person cheated". Never present it as an accusation.

## Before the judges arrive

```bash
docker compose up -d --build
python scripts/seed_demo.py --url http://localhost:8000 --data ./demo_data
```

This registers 13 events from genuine certificates and runs the class batch once, so results are ready. Then log in as `teacher` / `teacher123` (every demo account is listed on the login page with a **use** button).

## 0:00 – The problem (20 s)

"Students claim activity points and attendance with certificates. Proctors check them by eye, and attendance lists don't settle it: 'I was there, you missed me.' We look for evidence inside the file itself."

## 0:20 – Club head side (40 s)

* Log in as a club head (e.g. `acm.head` / `club12345`). **Register an event**: drop in one genuine certificate. The app reads the event name and date off it ("New event *Onam Utsavam 2.0*, 13 Sep 2026") and learns the design in a few seconds. Nothing to type.
* **Events** tab: each card shows the learned design with the name fields shaded amber.
* Open one card's facts: *made with Google Slides*, *name font Cinzel*, *fixed design 96%*.
* Click **Verify lock**: every genuine sample matches its SHA-256 hash, so nobody can swap the reference later.
* Show the **QR code**: future certificates carry a signed QR.

## 1:00 – Teacher side (90 s)

* **Check certificates** → drop the whole class folder (or Google Classroom's zip) plus the roster → about 25 s for 24 files. 75+ files at once is fine.
* Results are sorted by risk. Open the top ones:
  1. **AI-generated**: the image's own Content Credentials say *made with ChatGPT (gpt-image)*, and the design differs throughout (red boxes everywhere).
  2. **Made from someone else's certificate**: the PDF title still names the original recipient; the name is in a font the club never used.
  3. **Edited with code**: Producer is *pypdf*; two programs embedded fonts.
  4. **Date changed**: "14" → "16" at the exact spot every genuine copy prints the date; re-saved in iLovePDF.
* Filter **Matches genuine**: the genuine certificates we held back all pass, including screenshots.
* A late submission? **+ Add certificates** puts it into the same batch; **✕** removes a wrong file. Duplicates are re-checked each time.
* **Report (CSV)** for the HOD.

## 2:30 – Under the hood (30 s)

* Open `/docs`: every endpoint is documented and can be tried live.
* Open `/guide/detection`: every check, its weight and the scoring formula.
* "No black box: the fingerprint is plain JSON and PNG files; the optional LLM only rephrases findings, it never decides."

## Likely questions

| Question | Answer |
|---|---|
| *Can't a student just retype the name perfectly?* | If it's identical in font, size, colour and position and the metadata is stripped, design checks can't see it. That's why the next step is per-certificate signed QR codes; event-level signed QRs already work. Even then, the student has to get *every* layer right: metadata, fonts, save layers, title, lettering, wording, background. |
| *What about genuine screenshots or phone photos?* | They are aligned to the genuine design (SIFT + homography) and compared with tolerance for compression. Our held-back genuine screenshots all passed. |
| *Isn't a model trained on 3 samples useless?* | We don't train a classifier. We learn what is *invariant* across genuine samples, which works with 2–4 samples and needs no fakes. |
| *What if a club reissues certificates?* | The club uploads a sample of the new version; until then those get "needs a closer look", which is the safe default. |
| *Why not an attendance list?* | It's disputable ("you missed me"). Evidence in the file is objective, and the app explains it in plain English. |
| *Where's the AI?* | Computer vision (SIFT, perceptual hashing, Lab colour), OCR, provenance (C2PA), plus optional LLM explanations. |
| *Privacy?* | Self-hosted, admin-created accounts only, Privacy mode, nothing leaves the server unless the optional LLM is enabled. |

## Demo data format

```
demo_data/
  events.json                 {"events": [{"slug", "name", "club", "date",
                                           "samples": [{"file": "samples/<slug>/x.pdf", "recipient": "Name"}]}]}
  samples/<slug>/...          genuine certificates
  class_batch/...             submissions to check
  class_batch_roster.csv      file,student_name,usn
```

The seed script creates one club-head account per club, named `<club>.head` (e.g. `acm.head`, `oscode.head`) with password `club12345`, and lists them on the login page. Accounts made by older versions of the script (`head.bmsce.acm.student.chapter` and so on) are renamed to the short form when the server starts, as long as their password is still `club12345`.

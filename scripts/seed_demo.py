#!/usr/bin/env python3
"""Load the demo data into a running CertiGuard server, through its own API.

    python scripts/seed_demo.py --url http://localhost:8000 --data ./demo_data

Expects the demo data folder to contain:
    events.json            events, clubs and which sample files are genuine
    samples/<event>/...    genuine certificates per event
    class_batch/...        a class's submissions (optional)
    class_batch_roster.csv file,student_name,usn (optional)

It creates one club-head account per club, registers every event, uploads the
genuine samples (which builds each fingerprint) and, unless --no-batch is given,
runs the class batch as the demo teacher and prints the results table.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import httpx


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", ".", s.lower()).strip(".")[:30]


def login(c: httpx.Client, user: str, pw: str) -> dict:
    r = c.post("/api/auth/login", json={"username": user, "password": pw})
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--data", default="demo_data")
    ap.add_argument("--admin", default="admin")
    ap.add_argument("--admin-password", default="admin123")
    ap.add_argument("--teacher", default="teacher")
    ap.add_argument("--teacher-password", default="teacher123")
    ap.add_argument("--no-batch", action="store_true")
    a = ap.parse_args()
    data = Path(a.data)
    manifest = json.loads((data / "events.json").read_text())
    c = httpx.Client(base_url=a.url, timeout=300)
    admin = login(c, a.admin, a.admin_password)

    existing = {(e["name"], e["club"]): e for e in c.get("/api/events", headers=admin).json()}
    users = {u["username"] for u in c.get("/api/users", headers=admin).json()}
    for ev in manifest["events"]:
        head = "head." + slug(ev["club"])
        if head not in users:
            c.post("/api/users", headers=admin, json={"username": head, "password": "club12345",
                                                      "role": "club_head", "display_name": f"{ev['club']} head",
                                                      "club": ev["club"]}).raise_for_status()
            users.add(head)
        auth = login(c, head, "club12345")
        e = existing.get((ev["name"], ev["club"]))
        if not e:
            r = c.post("/api/events", headers=auth, json={"name": ev["name"], "event_date": ev.get("date")})
            r.raise_for_status()
            e = r.json()
        if e["status"] != "ready":
            files = [("files", (Path(s["file"]).name, (data / s["file"]).read_bytes())) for s in ev["samples"]]
            names = ",".join(s.get("recipient", "") for s in ev["samples"])
            t = time.time()
            r = c.post(f"/api/events/{e['id']}/samples", headers=auth, files=files, data={"recipients": names})
            r.raise_for_status()
            s = r.json()["summary"]
            print(f"  registered {ev['name']:<40} {len(files)} sample(s), fixed design "
                  f"{s['fixed_area_percent']}%, {s['name_fields']} name field(s)  [{time.time() - t:.1f}s]")
        else:
            print(f"  already registered: {ev['name']}")

    batch_dir = data / "class_batch"
    if a.no_batch or not batch_dir.exists():
        return 0
    teacher = login(c, a.teacher, a.teacher_password)
    files = [("files", (p.name, p.read_bytes())) for p in sorted(batch_dir.iterdir()) if p.is_file()]
    roster = data / "class_batch_roster.csv"
    if roster.exists():
        files.append(("roster", (roster.name, roster.read_bytes())))
    r = c.post("/api/verify/batch", headers=teacher, files=files, data={"label": "Demo class batch"})
    r.raise_for_status()
    bid = r.json()["id"]
    print(f"\nBatch {bid}: checking {r.json()['total']} certificates", end="", flush=True)
    while True:
        b = c.get(f"/api/verify/batches/{bid}", headers=teacher).json()
        if b["status"] == "done":
            break
        print(".", end="", flush=True)
        time.sleep(2)
    print(f"\n\n{'risk':>4}  {'verdict':<13} {'file':<45} event")
    for res in b["results"]:
        print(f"{res['risk']:>4}  {res['verdict']:<13} {res['filename'][:45]:<45} {res['event_name'] or '-'}")
    print(f"\nCounts: {b['counts']}\nOpen {a.url} and log in as teacher/teacher123 to see the evidence.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

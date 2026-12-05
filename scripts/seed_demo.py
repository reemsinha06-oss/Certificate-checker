#!/usr/bin/env python3
"""Load the demo data into a running CertiGuard server, through its own API.

    python scripts/seed_demo.py --url http://localhost:8000 --data ./demo_data

Expects the demo data folder to contain:
    events.json            events, clubs and which sample files are genuine
    samples/<event>/...    genuine certificates per event
    class_batch/...        a class's submissions (optional)
    class_batch_roster.csv file,student_name,usn (optional)

It creates one club-head account per club (<club>.head / club12345, listed on the
login page), registers every event, uploads the genuine samples (which builds each
fingerprint) and, unless --no-batch is given, runs the class batch as the demo
teacher and prints the results table.

By default events get the tidy names from events.json. With --by-certificate the
script registers them the way the web page does: it only uploads the genuine
certificates and the app reads each event's name and date off them.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import httpx


GENERIC = {"bmsce", "bms", "student", "students", "chapter", "club", "clubs", "the", "of", "and", "x",
           "society", "council", "literary", "debate", "ieee", "college", "engineering", "team", "forum"}


def short_club_name(club: str) -> str:
    """Same rule as the server: 'BMSCE ACM Student Chapter' -> 'acm'."""
    words = [w for w in re.findall(r"[a-z0-9]+", (club or "").lower()) if w not in GENERIC]
    return (words[0] if words else "club")[:20]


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
    ap.add_argument("--club-password", default="club12345", help="password for the club-head accounts it creates")
    ap.add_argument("--no-batch", action="store_true")
    ap.add_argument("--by-certificate", action="store_true",
                    help="register events from the certificates alone (names read off them)")
    a = ap.parse_args()
    data = Path(a.data)
    manifest = json.loads((data / "events.json").read_text())
    c = httpx.Client(base_url=a.url, timeout=300)
    admin = login(c, a.admin, a.admin_password)

    existing = {(e["name"], e["club"]): e for e in c.get("/api/events", headers=admin).json()}
    users = {u["username"] for u in c.get("/api/users", headers=admin).json()}
    clubs: dict[str, list[dict]] = {}
    for ev in manifest["events"]:
        clubs.setdefault(ev["club"], []).append(ev)
    for club, evs in clubs.items():
        head = short_club_name(club) + ".head"
        if head not in users:
            c.post("/api/users", headers=admin, json={"username": head, "password": a.club_password,
                                                      "role": "club_head", "display_name": f"{club} head",
                                                      "club": club, "demo": True}).raise_for_status()
            users.add(head)
        auth = login(c, head, a.club_password)
        if a.by_certificate:
            files = [("files", (Path(s["file"]).name, (data / s["file"]).read_bytes())) for ev in evs
                     for s in ev["samples"]]
            t = time.time()
            r = c.post("/api/events/from-certificates", headers=auth, files=files)
            r.raise_for_status()
            for f in r.json()["files"]:
                print(f"  {f['action']:<8} {f['event_name'] or '-':<45} from {f['file']}")
            for w in r.json()["warnings"]:
                print(f"  note: {w}")
            print(f"  ({club}: {time.time() - t:.1f}s)")
            continue
        for ev in evs:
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
    print(f"\nCounts: {b['counts']}\nOpen {a.url} and log in as {a.teacher} / {a.teacher_password} to see the evidence.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

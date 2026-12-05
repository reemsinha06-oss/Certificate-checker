"""Registering events from a certificate alone, bulk uploads (zips, folders) and
editing batches."""
import io
import time
import zipfile

from fastapi.testclient import TestClient

from app import services
from app.config import settings
from app.engine import eventinfo
from app.main import app
from tests.conftest import make_cert

PDF = "application/pdf"


def login(c, user, pw):
    r = c.post("/api/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def club_head(c, admin, username, club):
    r = c.post("/api/users", headers=admin, json={"username": username, "password": "club12345",
                                                 "role": "club_head", "club": club, "demo": True})
    assert r.status_code == 201, r.text
    return login(c, username, "club12345")


def zip_of(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def wait(c, headers, bid):
    for _ in range(240):
        b = c.get(f"/api/verify/batches/{bid}", headers=headers).json()
        if b["status"] == "done":
            return b
        time.sleep(0.5)
    raise AssertionError("batch did not finish")


def test_event_name_is_read_off_the_certificate():
    text = ("CERTIFICATE OF PARTICIPATION This is to certify that Asha Rao (1AB23CD456) has participated in "
            "“MedSynapse” organized by BMSCE LeoSatva on 23rd October 2026.")
    assert eventinfo.find_name(text)[0] == "MedSynapse"
    assert eventinfo.find_date(text) == "2026-10-23"
    assert eventinfo.find_recipient(text) == "Asha Rao"
    t2 = "This certificate is presented to: Asha Rao For participating in TECH QUEST organized by Protocol"
    assert eventinfo.find_name(t2)[0] == "Tech Quest"
    assert eventinfo.find_organiser(t2) == "Protocol"
    assert eventinfo.find_date('held on 4", 5" and 6" November 2026') == "2026-11-04"
    t3 = "For participating in ACME LEARNING PVT. LTD.'s Qcode Workshop: Simple AI conducted on 9 October 2026"
    assert eventinfo.find_name(t3)[0] == "Qcode Workshop: Simple AI"
    # a question paper is not a certificate, and its sentence fragments are not event names
    paper = ("Module 2 practice questions for the s on Your Syllabus, Tell me and I forget, teach me and I "
             "remember. Answer any five. Derive the expression for the power in a three phase circuit and "
             "explain the working of a single phase transformer with a neat diagram and phasor diagram.")
    assert eventinfo.find_name(paper)[1] < 0.3
    assert not eventinfo.looks_like_certificate(paper)
    assert eventinfo.looks_like_certificate(t3) and eventinfo.looks_like_certificate("")
    assert services.same_event_name("KernelX", "KernelX - Sensors Week 2026")
    assert not services.same_event_name("Tech Quest", "Brain Breaker")


def test_zip_uploads_are_unpacked():
    z = zip_of({"Class/Asha Rao/certificate.pdf": b"%PDF-1.4 a", "Class/Rahul.pdf": b"%PDF-1.4 b",
                "__MACOSX/Class/._Rahul.pdf": b"junk", "Class/.DS_Store": b"junk", "Class/notes.txt": b"x"})
    files, warnings = services.expand_uploads([("all.zip", z), ("loose.png", b"\x89PNG")])
    assert sorted(n for n, _ in files) == ["Asha Rao_certificate.pdf", "Class_Rahul.pdf", "loose.png"]
    assert warnings == []
    assert services.expand_uploads([("bad.zip", b"PK\x03\x04 not really")])[1]


def test_register_events_from_certificates_only():
    with TestClient(app) as c:
        admin = login(c, "admin", "admin123")
        robo = club_head(c, admin, "robo.head", "Robotics Club")
        cert = lambda who: make_cert(who, design="red", event="Robotics Bootcamp")  # noqa: E731
        asha = cert("Asha Rao")
        r = c.post("/api/events/from-certificates", headers=robo,
                   files=[("files", ("Asha_Rao.pdf", asha, PDF)),
                          ("files", ("certificate.pdf", cert("Rahul Nair"), PDF))])
        assert r.status_code == 201, r.text
        out = r.json()
        assert [e["name"] for e in out["events"]] == ["Robotics Bootcamp"]
        ev = out["events"][0]
        assert ev["event_date"] == "2026-10-14" and ev["status"] == "ready" and ev["club"] == "Robotics Club"
        assert ev["detected"]["name"] == "Robotics Bootcamp"
        assert {f["action"] for f in out["files"]} == {"created"}
        # the recipient of 'certificate.pdf' is read off the certificate itself
        assert {s["recipient_name"] for s in ev["samples"]} == {"Asha Rao", "Rahul Nair"}

        # another certificate of the same event (inside a zip) becomes an extra sample
        r = c.post("/api/events/from-certificates", headers=robo,
                   files=[("files", ("more.zip", zip_of({"Meera_Iyer.pdf": cert("Meera Iyer")}), "application/zip"))])
        f = r.json()["files"][0]
        assert (f["action"], f["event_id"]) == ("added", ev["id"]), r.text
        r = c.post("/api/events/from-certificates", headers=robo,
                   files=[("files", ("again.pdf", asha, PDF))])
        assert r.json()["files"][0]["action"] == "already"

        # a different event on the same template is kept apart, by its name
        r = c.post("/api/events/from-certificates", headers=robo,
                   files=[("files", ("x.pdf", make_cert("Asha Rao", design="red", event="Drone Racing"), PDF))])
        assert r.json()["files"][0]["action"] == "created"
        assert r.json()["events"][0]["name"] == "Drone Racing"

        # another club cannot add samples to it
        other = club_head(c, admin, "other.head", "Other Club")
        r = c.post("/api/events/from-certificates", headers=other,
                   files=[("files", ("y.pdf", cert("Kiran Shah"), PDF))])
        assert r.json()["files"][0]["action"] == "skipped"

        # fix the name; the hash lock is re-sealed
        r = c.patch(f"/api/events/{ev['id']}", headers=robo, json={"name": "Robotics Bootcamp 2026"})
        assert r.status_code == 200 and r.json()["name"] == "Robotics Bootcamp 2026"
        assert c.get(f"/api/events/{ev['id']}/integrity", headers=robo).json()["ok"] is True
        assert c.patch(f"/api/events/{ev['id']}", headers=other, json={"name": "Mine now"}).status_code == 403
        assert "robo.head" in {a["username"] for a in c.get("/api/auth/demo-accounts").json()}


def test_edit_a_batch():
    with TestClient(app) as c:
        teacher = login(c, "teacher", "teacher123")
        cert = lambda who: make_cert(who, design="red", event="Robotics Bootcamp")  # noqa: E731
        r = c.post("/api/verify/batch", headers=teacher, data={"label": "Sem 1"},
                   files=[("files", ("Meera_Iyer.pdf", cert("Meera Iyer"), PDF))])
        assert r.status_code == 202, r.text
        bid = r.json()["id"]
        wait(c, teacher, bid)

        z = zip_of({"Submissions/Kiran Shah/cert.pdf": cert("Kiran Shah"),
                    "Submissions/Rahul Nair/cert.pdf": cert("Rahul Nair")})
        r = c.post(f"/api/verify/batches/{bid}/files", headers=teacher,
                   files=[("files", ("late.zip", z, "application/zip"))])
        assert r.status_code == 202, r.text
        b = wait(c, teacher, bid)
        assert b["total"] == b["done"] == 3
        by_file = {x["filename"]: x for x in b["results"]}
        assert by_file["Kiran Shah_cert.pdf"]["student_name"] == "Kiran Shah"
        assert by_file["Kiran Shah_cert.pdf"]["verdict"] == "consistent"

        proctor = login(c, "proctor", "proctor123")
        assert c.delete(f"/api/verify/batches/{bid}", headers=proctor).status_code == 403
        r = c.delete(f"/api/verify/results/{by_file['Rahul Nair_cert.pdf']['id']}", headers=teacher)
        assert r.status_code == 200 and r.json()["total"] == 2
        assert "Rahul Nair_cert.pdf" not in {x["filename"] for x in r.json()["results"]}
        assert c.patch(f"/api/verify/batches/{bid}", headers=teacher, json={"label": "Sem 1 (final)"}).json()["label"] \
            == "Sem 1 (final)"
        assert c.delete(f"/api/verify/batches/{bid}", headers=teacher).status_code == 204
        assert c.get(f"/api/verify/batches/{bid}", headers=teacher).status_code == 404
        assert not (settings.data_dir / "uploads" / str(bid)).exists()
        assert not (settings.data_dir / "evidence" / str(bid)).exists()

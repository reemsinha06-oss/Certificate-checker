"""Settings for running on the public internet (scripts/go_live.sh): access code for the
demo-account list, replacement passwords, read-only demo data."""
import time

import pytest
from fastapi.testclient import TestClient

from app import db, manage, security, services
from app.config import settings
from app.main import app
from tests.conftest import make_cert

PDF = "application/pdf"
DEFAULTS = {"teacher": "teacher123", "hod": "hod123", "proctor": "proctor123", "admin": "admin123"}


def login(c, user, pw):
    return c.post("/api/auth/login", json={"username": user, "password": pw})


def auth(c, user, pw):
    r = login(c, user, pw)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c
    # put the documented passwords back for any test that runs later
    for u in db.all_("SELECT * FROM users WHERE demo=1 OR username='admin'"):
        pw = DEFAULTS.get(u["username"], "club12345")
        db.run("UPDATE users SET password_hash=?, demo_password=? WHERE id=?", security.hash_password(pw),
               pw if u["demo"] else None, u["id"])


def test_access_code_hides_the_demo_accounts(client, monkeypatch):
    assert client.get("/api/auth/demo-accounts").json()
    monkeypatch.setattr(settings, "access_code", "s3cret-code")
    assert client.get("/api/auth/demo-accounts").json() == []
    assert client.get("/api/auth/demo-accounts?code=wrong").json() == []
    shown = client.get("/api/auth/demo-accounts?code=s3cret-code").json()
    assert {"teacher", "hod", "proctor"} <= {a["username"] for a in shown}


def test_live_passwords_replace_the_documented_ones(client, monkeypatch):
    monkeypatch.setattr(settings, "demo_password", "demo-live1")
    monkeypatch.setattr(settings, "admin_password", "admin-live-pw")
    security.ensure_admin_and_demo_users()
    assert login(client, "teacher", "teacher123").status_code == 401
    assert login(client, "admin", "admin123").status_code == 401
    assert login(client, "teacher", "demo-live1").status_code == 200
    assert login(client, "proctor", "demo-live1").status_code == 200
    assert login(client, "admin", "admin-live-pw").status_code == 200
    shown = {a["username"]: a for a in client.get("/api/auth/demo-accounts").json()}
    assert "admin" not in shown                      # never advertised with a non-default password
    assert shown["teacher"]["password"] == "demo-live1"
    heads = [a for a in shown.values() if a["role"] == "club_head"]
    assert heads and all(a["password"] == "demo-live1" for a in heads)
    assert all(login(client, a["username"], "demo-live1").status_code == 200 for a in heads)
    assert client.get("/api/health").json()["privacy_default"] is False


def test_demo_accounts_from_an_old_database_get_the_live_password(client, monkeypatch):
    # version 1.0 had no demo flag: its teacher/hod/proctor have demo=0 and the documented passwords
    db.run("UPDATE users SET demo=0, demo_password=NULL WHERE username IN ('teacher','hod','proctor')")
    monkeypatch.setattr(settings, "demo_password", "demo-live2")
    security.ensure_admin_and_demo_users()
    for u in ("teacher", "hod", "proctor"):
        assert login(client, u, DEFAULTS[u]).status_code == 401
        assert login(client, u, "demo-live2").status_code == 200
    assert {"teacher", "hod", "proctor"} <= {a["username"] for a in client.get("/api/auth/demo-accounts").json()}
    # an account someone gave a real password is left alone
    db.run("UPDATE users SET demo=0, demo_password=NULL, password_hash=? WHERE username='proctor'",
           security.hash_password("my-own-secret"))
    security.ensure_admin_and_demo_users()
    assert login(client, "proctor", "my-own-secret").status_code == 200
    assert "proctor" not in {a["username"] for a in client.get("/api/auth/demo-accounts").json()}
    db.run("UPDATE users SET demo=1 WHERE username='proctor'")


def test_non_certificates_do_not_become_events(client):
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_textbox(pymupdf.Rect(50, 50, 550, 800), "ESC practice questions. Module 2. " + " ".join(
        ["Derive the expression for power in a three phase circuit and explain the transformer."] * 6),
        fontsize=11)
    admin = auth(client, "admin", "admin123")
    r = client.post("/api/events/from-certificates", headers=admin, data={"club": "Test Club"},
                    files=[("files", ("questions.pdf", doc.tobytes(), PDF))])
    assert r.status_code == 422 and "does not look like a certificate" in r.json()["detail"], r.text


def test_demo_data_is_read_only_except_for_the_admin(client):
    admin = auth(client, "admin", "admin123")
    r = client.post("/api/users", headers=admin, json={"username": "quiz.head", "password": "club12345",
                                                      "role": "club_head", "club": "Quiz Club"})
    assert r.status_code == 201, r.text
    quiz = auth(client, "quiz.head", "club12345")
    asha = make_cert("Asha Rao", design="red", event="Quiz Night")
    r = client.post("/api/events/from-certificates", headers=quiz, files=[("files", ("Asha_Rao.pdf", asha, PDF))])
    ev = r.json()["events"][0]
    teacher = auth(client, "teacher", "teacher123")
    r = client.post("/api/verify/batch", headers=teacher, files=[("files", ("Asha_Rao.pdf", asha, PDF))])
    bid = r.json()["id"]
    for _ in range(240):
        b = client.get(f"/api/verify/batches/{bid}", headers=teacher).json()
        if b["status"] == "done":
            break
        time.sleep(0.5)
    assert manage.main(["manage", "lock-demo"]) == 0
    assert manage.main(["manage", "status"]) == 0

    b = client.get(f"/api/verify/batches/{bid}", headers=teacher).json()
    assert b["locked"] and b["results"][0]["locked"]
    for call in (lambda: client.delete(f"/api/verify/batches/{bid}", headers=teacher),
                 lambda: client.patch(f"/api/verify/batches/{bid}", headers=teacher, json={"label": "x"}),
                 lambda: client.post(f"/api/verify/batches/{bid}/files", headers=teacher,
                                     files=[("files", ("a.pdf", asha, PDF))]),
                 lambda: client.delete(f"/api/verify/results/{b['results'][0]['id']}", headers=teacher),
                 lambda: client.patch(f"/api/events/{ev['id']}", headers=quiz, json={"name": "Renamed"}),
                 lambda: client.delete(f"/api/events/{ev['id']}", headers=quiz)):
        r = call()
        assert r.status_code == 403 and "demo data" in r.json()["detail"], r.text
    # another certificate of the locked event is not added to it
    r = client.post("/api/events/from-certificates", headers=quiz,
                    files=[("files", ("Rahul.pdf", make_cert("Rahul Nair", design="red", event="Quiz Night"), PDF))])
    assert r.json()["files"][0]["action"] == "already", r.text
    assert len(client.get(f"/api/events/{ev['id']}", headers=quiz).json()["samples"]) == 1
    # anything made after the lock can be changed as usual
    r = client.post("/api/verify/batch", headers=teacher, files=[("files", ("Asha_Rao.pdf", asha, PDF))])
    assert client.delete(f"/api/verify/batches/{r.json()['id']}", headers=teacher).status_code == 204
    # the admin can still change the demo data
    assert client.delete(f"/api/verify/batches/{bid}", headers=admin).status_code == 204
    assert client.delete(f"/api/events/{ev['id']}", headers=admin).status_code == 204
    services.unlock_demo_data()

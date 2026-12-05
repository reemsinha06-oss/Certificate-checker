"""End-to-end API test: club head registers an event, teacher checks a batch."""
import time

from fastapi.testclient import TestClient

from app.main import app


def login(c, user, pw):
    r = c.post("/api/auth/login", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_full_flow(certs):
    with TestClient(app) as c:
        assert c.get("/api/health").json()["status"] == "ok"
        assert c.get("/api/events").status_code == 401

        admin = login(c, "admin", "admin123")
        r = c.post("/api/users", headers=admin, json={"username": "demo.head", "password": "club12345",
                                                     "role": "club_head", "club": "Demo Student Chapter",
                                                     "demo": True})
        assert r.status_code == 201, r.text
        demo = {a["username"]: a for a in c.get("/api/auth/demo-accounts").json()}
        assert demo["demo.head"]["password"] == "club12345" and "clubhead" not in demo
        assert {"teacher", "hod", "proctor", "admin"} <= set(demo)
        club = login(c, "demo.head", "club12345")
        ev = c.post("/api/events", headers=club, json={"name": "API Demo Orientation"}).json()
        r = c.post(f"/api/events/{ev['id']}/samples", headers=club,
                   files=[("files", ("Asha_Rao.pdf", certs["a"], "application/pdf")),
                          ("files", ("Rahul_Nair.pdf", certs["b"], "application/pdf"))],
                   data={"recipients": "Asha Rao, Rahul Nair"})
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "ready"
        assert c.get(f"/api/events/{ev['id']}/integrity", headers=club).json()["ok"] is True
        assert c.get(f"/api/events/{ev['id']}/qr.png", headers=club).content[:4] == b"\x89PNG"

        teacher = login(c, "teacher", "teacher123")
        assert c.post("/api/events", headers=teacher, json={"name": "nope"}).status_code == 403
        r = c.post("/api/verify/batch", headers=teacher,
                   files=[("files", ("Meera_Iyer.pdf", certs["c"], "application/pdf")),
                          ("files", ("Kiran_Shah.pdf", certs["date"], "application/pdf"))])
        assert r.status_code == 202, r.text
        bid = r.json()["id"]
        for _ in range(120):
            b = c.get(f"/api/verify/batches/{bid}", headers=teacher).json()
            if b["status"] == "done":
                break
            time.sleep(0.5)
        verdicts = {x["filename"]: x["verdict"] for x in b["results"]}
        assert verdicts["Meera_Iyer.pdf"] == "consistent"
        assert verdicts["Kiran_Shah.pdf"] in ("review", "high_risk")
        rid = b["results"][0]["id"]
        assert c.get(f"/api/verify/results/{rid}/evidence.png", headers=teacher).status_code == 200
        assert "risk" in c.get(f"/api/verify/batches/{bid}/report.csv", headers=teacher).text

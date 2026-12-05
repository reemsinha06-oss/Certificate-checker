"""Engine tests on synthetic certificates (no real student data)."""
import pymupdf
import pytest

from app.engine.ingest import load
from app.engine.pipeline import Engine
from app.engine.util import find_usn, name_from_filename, name_match


@pytest.fixture(scope="module")
def engine(tmp_path_factory, certs):
    eng = Engine(tmp_path_factory.mktemp("fp"), b"test-secret")
    docs = [load(certs["a"], "Asha_Rao.pdf"), load(certs["b"], "Rahul_Nair.pdf")]
    fp = eng.build(1, "Demo Orientation", docs, ["Asha Rao", "Rahul Nair"], {})
    assert fp.regions, "name field should be found"
    return eng


def codes(result):
    return {f["code"] for f in result["flags"] if f["weight"] > 0}


def test_genuine_passes(engine, certs):
    r, png, png_private = engine.verify(load(certs["c"], "Meera_Iyer.pdf"), "Meera Iyer", explain=False)
    assert r["event_name"] == "Demo Orientation"
    assert r["verdict"] == "consistent", r["flags"]
    assert png[:4] == b"\x89PNG" and png_private[:4] == b"\x89PNG"


def test_changed_date_is_caught(engine, certs):
    r, *_ = engine.verify(load(certs["date"], "Kiran_Shah.pdf"), "Kiran Shah", explain=False)
    assert "TEXT_NUMBER_CHANGED" in codes(r)
    assert r["verdict"] in ("review", "high_risk")


def test_title_naming_someone_else(engine, certs):
    r, *_ = engine.verify(load(certs["other_title"], "Kiran_Shah.pdf"), "Kiran Shah", explain=False)
    assert "META_TITLE_OTHER_PERSON" in codes(r)


def test_foreign_name_font(engine, certs):
    r, *_ = engine.verify(load(certs["font"], "Kiran_Shah.pdf"), "Kiran Shah", explain=False)
    assert {"NAME_FONT", "META_FOREIGN_FONT"} & codes(r)


def test_edited_after_saving(engine, certs, tmp_path):
    p = tmp_path / "edited.pdf"
    p.write_bytes(certs["c"])
    doc = pymupdf.open(p)
    doc[0].insert_text((600, 560), "x", fontsize=8, fontname="cour")
    doc.saveIncr()
    r, *_ = engine.verify(load(p.read_bytes(), "Meera_Iyer.pdf"), "Meera Iyer", explain=False)
    assert "META_INCREMENTAL" in codes(r)


def test_name_mismatch_with_roster(engine, certs):
    r, *_ = engine.verify(load(certs["c"], "x.pdf"), "Someone Else", student_source="roster", explain=False)
    assert "NAME_MISMATCH" in codes(r)


def test_unregistered_design(engine, certs):
    r, *_ = engine.verify(load(certs["other_event"], "Kiran_Shah.pdf"), "Kiran Shah", explain=False)
    assert r["verdict"] in ("unregistered", "review", "high_risk")


def test_helpers():
    assert find_usn("bearing USN 1AB23CD456-T has") == "1AB23CD456T"
    assert find_usn("(IAB23CD457-T)") == "1AB23CD457T"
    assert name_from_filename("Certificate_-_Asha_Rao.pdf") == "Asha Rao"
    assert name_match("Kiran Agarwal", "Kiran Agrawal") >= 0.99

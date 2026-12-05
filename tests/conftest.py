"""Synthetic certificates for the tests: a tiny 'club template' rendered with PyMuPDF,
so tests need no real student data."""
import os
import sys
import tempfile
from pathlib import Path

import pymupdf
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="certiguard-test-"))
os.environ.setdefault("WORKERS", "1")


def make_cert(name: str, date: str = "14th", title: str | None = None, design: str = "blue",
              name_font: str = "tiro", event: str = "Demo Club Orientation") -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=842, height=595)
    colour = (0.12, 0.2, 0.45) if design == "blue" else (0.55, 0.1, 0.1)
    page.draw_rect(page.rect, color=colour, fill=colour)
    page.draw_rect(pymupdf.Rect(40, 40, 802, 555), color=(1, 1, 1), fill=(0.98, 0.97, 0.94))
    page.draw_circle((110, 110), 38, color=colour, fill=colour)
    page.insert_text((300, 150), "CERTIFICATE", fontsize=44, fontname="hebo", color=colour)
    page.insert_text((330, 190), "OF PARTICIPATION", fontsize=20, fontname="helv", color=(0.2, 0.2, 0.2))
    page.insert_text((330, 240), "This is proudly presented to", fontsize=16, fontname="helv")
    page.insert_text((300, 300), name, fontsize=32, fontname=name_font, color=(0.1, 0.1, 0.3))
    page.draw_line((220, 315), (620, 315), color=colour, width=1.5)
    page.insert_text((150, 360), f"for attending the {event} held on {date} October 2026",
                     fontsize=16, fontname="helv")
    page.insert_text((240, 390), "organised by the Demo Student Chapter of the college",
                     fontsize=14, fontname="helv")
    for x, who in ((140, "Chairperson"), (360, "Faculty Advisor"), (580, "Vice Chair")):
        page.draw_line((x, 480), (x + 140, 480), color=(0.2, 0.2, 0.2), width=1)
        page.insert_text((x + 20, 500), who, fontsize=12, fontname="helv")
    doc.set_metadata({"title": title if title is not None else name, "creator": "Google",
                      "producer": "Google"})
    return doc.tobytes()


@pytest.fixture(scope="session")
def certs():
    return {
        "a": make_cert("Asha Rao"),
        "b": make_cert("Rahul Nair"),
        "c": make_cert("Meera Iyer"),
        "date": make_cert("Kiran Shah", date="16th"),
        "other_title": make_cert("Kiran Shah", title="Asha Rao"),
        "font": make_cert("Kiran Shah", name_font="cour"),
        "other_event": make_cert("Kiran Shah", design="red"),
    }

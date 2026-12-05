"""Signed event QR codes.

Each registered event gets a QR code the club can print on future certificates.
The payload is ``CERTIGUARD|1|<event id>|<signature>`` where the signature is an
HMAC-SHA256 of the event id with the server's secret key, so a student cannot
make a valid QR for an event that does not exist or copy-paste one that has
been tampered with."""
from __future__ import annotations

import hashlib
import hmac
import io

import cv2
import numpy as np
import qrcode

PREFIX = "CERTIGUARD"


def _sig(event_id: int, secret: bytes) -> str:
    return hmac.new(secret, f"{PREFIX}|{event_id}".encode(), hashlib.sha256).hexdigest()[:16]


def payload(event_id: int, secret: bytes) -> str:
    return f"{PREFIX}|1|{event_id}|{_sig(event_id, secret)}"


def png(data: str) -> bytes:
    img = qrcode.make(data, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def read(img_bgr: np.ndarray) -> list[str]:
    det = cv2.QRCodeDetector()
    found = []
    try:
        ok, decoded, _, _ = det.detectAndDecodeMulti(img_bgr)
        if ok:
            found = [d for d in decoded if d]
    except cv2.error:
        pass
    if not found:
        try:
            d, _, _ = det.detectAndDecode(img_bgr)
            if d:
                found = [d]
        except cv2.error:
            pass
    return found


def check(texts: list[str], secret: bytes) -> dict | None:
    """Return {'event_id', 'valid'} for the first CertiGuard QR found, else None."""
    for t in texts:
        parts = t.strip().split("|")
        if len(parts) == 4 and parts[0] == PREFIX:
            try:
                eid = int(parts[2])
            except ValueError:
                return {"event_id": None, "valid": False, "raw": t}
            return {"event_id": eid, "valid": hmac.compare_digest(parts[3], _sig(eid, secret)),
                    "raw": t}
    return None

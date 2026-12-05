"""Read an event's name, date and organiser off a certificate, so a club head can
register an event just by uploading a genuine certificate.

Certificates phrase it in a handful of ways, all handled here:
    'has participated in “MedSynapse” organized by ...'
    'For participating in TECH QUEST organized by Protocol ...'
    'for attending BMSCE ACM STUDENT CHAPTER Orientation 2026-27 held on ...'
    'demonstrated during KernelX organized on 4th, 5th and 6th November 2026'
    'for actively participating in Traitors, a 4-round murder mystery event ...'
If an LLM is configured it is asked first; the rules below are the fallback."""
from __future__ import annotations

import json
import logging
import re
from datetime import date

import httpx

from .ingest import Document
from .util import norm_text

log = logging.getLogger("certiguard.eventinfo")

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MONTH_RE = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
# superscript ordinals often come out of OCR as stray quotes: 14"" October, 4", 5" and 6" November
_SUP = r"(?:\s*(?:st|nd|rd|th))?[^\w\s]{0,3}"
DATE_DMY = re.compile(r"\b(\d{1,2})" + _SUP + r"(?:\s*(?:,|and|&|-|to)\s*\d{1,2}" + _SUP + r")*\s*(?:of\s+)?"
                      + _MONTH_RE + r"[a-z]*\W{0,3}(\d{4})", re.I)
DATE_MDY = re.compile(_MONTH_RE + r"[a-z]*\s+(\d{1,2})(?:st|nd|rd|th)?\s*,?\s*(\d{4})", re.I)
DATE_NUM = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](20\d{2})\b")

TRIGGER = re.compile(
    r"(?:participat(?:ed|ing|ion)\s+in|for\s+attending|attended|attending|during|"
    r"successfully\s+completing|for\s+completing|completed|for\s+the|volunteered\s+(?:for|in|at)|"
    r"(?:worked|contributed)\s+(?:on|to|for)\s+[a-z ]{0,25}?\s+for|winner\s+of|position\s+in)\s+",
    re.I)
STOP = re.compile(
    r"\s+(?:organi[sz]ed|organi[sz]ing|conducted|held|hosted|on\s+the\s+occasion|on\s+account|"
    r"in\s+(?:collaboration|association)|by\s+|at\s+(?:the\s+)?(?:bms|auditorium)|from\s+\d|on\s+\d|"
    r"which\s+was|as\s+part)|\s*[,;:]\s+(?:a|an|the|which|organi[sz]ed|held|conducted|on)\b|[.;](?:\s|$)|\s+-\s+held",
    re.I)
ORGANISER = re.compile(r"organi[sz]ed\s+by\s+(?:the\s+)?(.{3,70}?)(?=\s+(?:in\s+collaboration|in\s+association|"
                       r"on\s+|at\s+|held|conducted|from\s|as\s+part)|[,.;]|$)", re.I)
POSSESSIVE = re.compile(r"[^'\u2019]{2,60}?['\u2019]s\s+(?=[A-Za-z0-9\"\u201c])")
QUOTED = re.compile(r"[\"“‘']\s*([^\"”’']{2,60}?)\s*[\"”’']")

ACRONYMS = {"BMSCE", "BMS", "IEEE", "EMBS", "ACM", "CSE", "AIML", "ISE", "ECE", "EEE", "VTU", "AI", "ML",
            "P2P", "MC", "GDG", "IIT", "NSS", "NCC", "PES", "SC", "IOT", "AR", "VR", "UI", "UX"}
GENERIC = {"this", "the", "event", "certificate", "participation", "workshop", "session", "program",
           "programme", "competition", "club", "orientation"}


SMALL = {"a", "an", "and", "the", "of", "in", "on", "for", "with", "to", "by", "at", "or"}


def _titlecase(name: str) -> str:
    """'TECH QUEST' -> 'Tech Quest', 'MC orientation' -> 'MC Orientation'. Single-word
    names ('EMBED', 'KernelX') and mixed-case words are kept exactly as printed."""
    words = name.split()
    if len(words) == 1:
        return name
    out = []
    for i, w in enumerate(words):
        core = re.sub(r"[^A-Za-z0-9]", "", w)
        if core.isupper() and core.upper() not in ACRONYMS and len(core) > 2:
            w = w.capitalize()
        elif core.islower() and (i == 0 or core not in SMALL) and len(core) > 2:
            w = w[:1].upper() + w[1:]
        out.append(w)
    return " ".join(out)


def _clean(name: str) -> str:
    name = re.sub(r"\s+", " ", name).strip(" .,:;-–—\"'“”")
    name = re.sub(r"^(?:the|a|an)\s+", "", name, flags=re.I)
    return _titlecase(name)


def _clean_org(org: str) -> str:
    org = re.sub(r"\s+", " ", org).strip(" .,:;-")
    return re.sub(r"^the\s+", "", org, flags=re.I)


FILLER = {"a", "an", "and", "the", "of", "in", "on", "for", "with", "to", "by", "at", "or", "me", "i", "you",
          "your", "we", "our", "us", "is", "are", "was", "it", "this", "that", "be", "will", "as", "from"}
CERT_WORDS = re.compile(r"certif|award|present|appreciat|participat|achiev|complet|recogni|honou?r|"
                        r"excellence|merit|volunteer|attend|winner|felicitat", re.I)


def _plausibility(name: str, words: list[str]) -> float:
    """How much a captured phrase looks like an event name rather than a sentence fragment:
    'Tech Quest' 1.0; 's on Your Syllabus, Tell me and I' (OCR of a non-certificate) 0.2."""
    score = 1.0
    if name[0].islower() or (len(words[0]) == 1 and words[0].isalpha() and words[0] not in "AI"):
        score -= 0.5                                   # starts mid-word or with a stray letter
    filler = sum(w.lower() in FILLER for w in words)
    if len(words) >= 4 and filler / len(words) > 0.4:
        score -= 0.4                                   # reads like a sentence
    if "," in name and len(words) > 4:
        score -= 0.2
    return max(score, 0.0)


def looks_like_certificate(text: str) -> bool:
    """False for documents with plenty of readable text but none of the words certificates use
    (question papers, notes...). Short or unreadable text gets the benefit of the doubt."""
    t = norm_text(text)
    return len(re.findall(r"[A-Za-z]{3,}", t)) < 25 or bool(CERT_WORDS.search(t))


def find_date(text: str) -> str | None:
    t = norm_text(text)
    for rx, order in ((DATE_DMY, "dmy"), (DATE_MDY, "mdy")):
        for m in rx.finditer(t):
            try:
                if order == "dmy":
                    d, mon, y = int(m.group(1)), MONTHS[m.group(2)[:3].lower()], int(m.group(3))
                else:
                    mon, d, y = MONTHS[m.group(1)[:3].lower()], int(m.group(2)), int(m.group(3))
                if 2000 <= y <= 2100:
                    return date(y, mon, d).isoformat()
            except (ValueError, KeyError):
                continue
    m = DATE_NUM.search(t)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(2)), int(m.group(1))).isoformat()
        except ValueError:
            return None
    return None


def find_organiser(text: str) -> str | None:
    m = ORGANISER.search(norm_text(text))
    return _clean_org(m.group(1)) if m else None


def find_name(text: str, recipient: str | None = None) -> tuple[str | None, float]:
    t = re.sub(r"\s+", " ", norm_text(text))
    best: tuple[str | None, float] = (None, 0.0)
    for m in TRIGGER.finditer(t):
        tail = t[m.end():m.end() + 160]
        # "...participating in ACME LEARNING PVT. LTD.'s Qcode Workshop conducted on..." -> the part after 's
        poss = POSSESSIVE.match(tail)
        if poss:
            tail = tail[poss.end():]
        q = QUOTED.match(tail) or QUOTED.search(tail[:90])
        if q and q.start() < 20:
            name, score = q.group(1), 0.95
        else:
            stop = STOP.search(tail)
            name = tail[:stop.start()] if stop else tail[:60]
            score = 0.75
        name = _clean(name)
        words = re.findall(r"[A-Za-z0-9]+", name)
        if not words or len(name) < 3 or len(words) > 10:
            continue
        if recipient and recipient.lower() in name.lower():
            continue
        if all(w.lower() in GENERIC for w in words):
            score = 0.35
        score = min(score, _plausibility(name, words))
        if score > best[1]:
            best = (name, score)
    if best[0] is None:
        q = QUOTED.search(t)
        if q:
            best = (_clean(q.group(1)), 0.5)
    return best


def from_llm(text: str, settings) -> dict | None:
    if not settings or not settings.llm_api_key or settings.llm_provider == "none":
        return None
    prompt = ("From this certificate text, return JSON with keys event_name (the event or activity, as printed), "
              "event_date (YYYY-MM-DD of the first day, or null) and organiser (club or body, or null). "
              "Return only the JSON.\n\n" + text[:3000])
    try:
        if settings.llm_provider == "anthropic":
            r = httpx.post("https://api.anthropic.com/v1/messages", timeout=20, headers={
                "x-api-key": settings.llm_api_key, "anthropic-version": "2023-06-01"}, json={
                "model": settings.llm_model, "max_tokens": 200, "messages": [{"role": "user", "content": prompt}]})
            r.raise_for_status()
            out = "".join(b.get("text", "") for b in r.json().get("content", []))
        else:
            r = httpx.post(f"{settings.llm_base_url.rstrip('/')}/chat/completions", timeout=20, headers={
                "Authorization": f"Bearer {settings.llm_api_key}"}, json={
                "model": settings.llm_model, "max_tokens": 200, "messages": [{"role": "user", "content": prompt}]})
            r.raise_for_status()
            out = r.json()["choices"][0]["message"]["content"]
        data = json.loads(out[out.find("{"):out.rfind("}") + 1])
        if data.get("event_name"):
            return {"name": _clean(str(data["event_name"])), "date": data.get("event_date"),
                    "organiser": data.get("organiser"), "confidence": 0.9, "source": "llm"}
    except Exception as exc:  # noqa: BLE001
        log.warning("LLM event extraction failed: %s", exc)
    return None


def extract(doc: Document, recipient: str | None = None, settings=None) -> dict:
    """{'name', 'date', 'organiser', 'confidence', 'source'} read from one certificate."""
    text = doc.text
    llm = from_llm(text, settings)
    if llm:
        llm["date"] = llm.get("date") or find_date(text)
        return llm
    name, conf = find_name(text, recipient)
    if name and conf < 0.3:
        name, conf = None, 0.0                         # better "please name it" than a wrong name
    organiser = find_organiser(text)
    if name and conf < 0.5 and organiser:  # 'the club orientation event' -> 'INKSANITY Club Orientation Event'
        name = f"{organiser} {name}"
    return {"name": name, "date": find_date(text), "organiser": organiser,
            "confidence": round(conf, 2), "source": "text"}


RECIPIENT_TRIGGER = re.compile(
    r"(?:certify|certified)\s+that\s*:?|(?:presented|awarded|given|conferred)\s+(?:up)?(?:on|to)\s*:?", re.I)
_NAME_STOP = {"of", "from", "has", "have", "had", "bearing", "with", "usn", "student", "for", "in", "who", "is",
              "a", "an", "the", "studying", "department", "dept", "branch", "and", "at", "on", "participated",
              "successfully", "actively", "this", "certificate"}


def find_recipient(text: str) -> str | None:
    """'This is to certify that Asha Rao (1AB23CD456) has participated ...' -> 'Asha Rao'.
    Only used when the file name does not already say whose certificate it is."""
    t = re.sub(r"\s+", " ", norm_text(text))
    for m in RECIPIENT_TRIGGER.finditer(t):
        words = []
        for w in re.split(r"\s+", t[m.end():m.end() + 80].strip()):
            core = w.strip(".,:;")
            if (not core or core.lower() in _NAME_STOP or any(ch.isdigit() for ch in core)
                    or not re.fullmatch(r"[A-Za-z][A-Za-z.'-]*", core)):
                break
            words.append(core)
            if len(words) == 5 or w.endswith((",", ";", ":")):
                break
        if 1 <= len(words) <= 5 and sum(len(w) for w in words) >= 3:
            return " ".join(w.capitalize() if w.islower() or w.isupper() else w for w in words)
    return None

"""Turn flags into a risk score, a verdict and a short explanation.

Scores combine like independent pieces of evidence: risk = 1 - ∏(1 - wᵢ/100).
Two medium flags (20 + 20) give 36; one high flag (40) plus one medium (20) give 52.
This keeps many weak hints from adding up to "certainly fake"."""
from __future__ import annotations

import json
import logging

import httpx

log = logging.getLogger("certiguard.verdict")

VERDICTS = {
    "consistent": "Matches the genuine certificates",
    "review": "Needs a closer look",
    "high_risk": "Likely edited or fake",
    "unregistered": "Event not registered",
}


def risk(flags: list[dict]) -> int:
    p = 1.0
    for f in flags:
        p *= 1 - min(max(f["weight"], 0), 95) / 100
    return round(100 * (1 - p))


def verdict(score: int, matched: bool) -> str:
    if not matched:
        return "unregistered"
    if score >= 60:
        return "high_risk"
    if score >= 30:
        return "review"
    return "consistent"


def _lc(title: str) -> str:
    """Lower-case only the first letter, keeping names like iLovePDF, AI, PDF intact."""
    return title[:1].lower() + title[1:] if title[1:2].islower() else title


def summary(v: str, flags: list[dict], event: str | None, name: str | None,
            same_design_as: str | None = None) -> str:
    strong = [f for f in sorted(flags, key=lambda f: -f["weight"]) if f["weight"] >= 10]
    who = f" for {name}" if name else ""
    if v == "unregistered":
        base = ("No registered event matches this certificate"
                + (f"; it uses the {same_design_as} design but different wording" if same_design_as else "")
                + ". Ask the issuing club or organiser to confirm it.")
        if strong:
            base += " File checks: " + "; ".join(_lc(f["title"]) for f in strong[:2]) + "."
        return base
    if v == "consistent":
        return f"Matches the genuine {event} certificates{who}: same design, wording, lettering and file profile."
    lead = "Needs a closer look" if v == "review" else "Likely edited"
    return f"{lead}{who} ({event}): " + "; ".join(_lc(f["title"]) for f in strong[:3]) + "."


def llm_explain(result: dict, settings) -> str | None:
    """Optional: ask an LLM to phrase the findings for a teacher. Off unless an API key
    is configured; the app works fully without it."""
    if not settings.llm_api_key or settings.llm_provider == "none":
        return None
    findings = {
        "verdict": VERDICTS.get(result["verdict"], result["verdict"]),
        "risk": result["risk"],
        "event": result.get("event_name"),
        "name_on_certificate": result.get("name"),
        "student": result.get("student_name"),
        "findings": [{"title": f["title"], "detail": f["detail"]} for f in result["flags"]
                     if f["weight"] > 0][:8],
    }
    system = ("You help a college teacher review student certificates. In at most two short "
              "sentences, explain the findings below in plain English. Say what was checked and "
              "what looks wrong. Never call it proof of cheating; say what to ask the student or "
              "club. Do not invent facts.")
    user = json.dumps(findings, ensure_ascii=False)
    try:
        if settings.llm_provider == "anthropic":
            r = httpx.post("https://api.anthropic.com/v1/messages", timeout=20, headers={
                "x-api-key": settings.llm_api_key, "anthropic-version": "2023-06-01",
                "content-type": "application/json"}, json={
                "model": settings.llm_model, "max_tokens": 200, "system": system,
                "messages": [{"role": "user", "content": user}]})
            r.raise_for_status()
            return "".join(b.get("text", "") for b in r.json().get("content", [])).strip() or None
        base = settings.llm_base_url.rstrip("/")
        r = httpx.post(f"{base}/chat/completions", timeout=20, headers={
            "Authorization": f"Bearer {settings.llm_api_key}"}, json={
            "model": settings.llm_model, "max_tokens": 200,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip() or None
    except Exception as exc:  # noqa: BLE001 - explanations are optional
        log.warning("LLM explanation failed: %s", exc)
        return None

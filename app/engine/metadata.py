"""Metadata forensics.

Most students who edit a certificate never clean the file's metadata. A PDF
re-saved in iLovePDF says so in its Producer field, text added with a PDF editor
brings its own font, a Python script leaves "pypdf" behind, and a Google Slides
export names the person it was made for in its Title. This module reads those
traces (``extract_*``) and compares them with what genuine certificates for the
same event look like (``learn_profile`` / ``analyse``)."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime

from PIL import ExifTags, Image

from .util import name_match, name_tokens

# ----------------------------------------------------------------------------
# Known software, matched case-insensitively against Producer / Creator / XMP.
# category: editor  - can change text in place
#           script  - programmatic PDF library (someone wrote code to change it)
#           converter / print / scan - re-processed, original structure lost
#           design  - where certificates are normally designed
# ----------------------------------------------------------------------------
KNOWN_TOOLS: list[tuple[str, str, str]] = [
    ("ilovepdf", "converter", "iLovePDF"),
    ("smallpdf", "editor", "Smallpdf"),
    ("sejda", "editor", "Sejda PDF editor"),
    ("pdfescape", "editor", "PDFescape"),
    ("pdf candy", "editor", "PDF Candy"),
    ("pdfcandy", "editor", "PDF Candy"),
    ("soda pdf", "editor", "Soda PDF"),
    ("xodo", "editor", "Xodo"),
    ("pdffiller", "editor", "pdfFiller"),
    ("dochub", "editor", "DocHub"),
    ("foxit", "editor", "Foxit PDF Editor"),
    ("pdf-xchange", "editor", "PDF-XChange Editor"),
    ("nitro", "editor", "Nitro PDF"),
    ("pdfelement", "editor", "Wondershare PDFelement"),
    ("wondershare", "editor", "Wondershare PDFelement"),
    ("acrobat", "editor", "Adobe Acrobat"),
    ("photoshop", "editor", "Adobe Photoshop"),
    ("gimp", "editor", "GIMP"),
    ("pypdf2", "script", "PyPDF2 (Python)"),
    ("pypdf", "script", "pypdf (Python)"),
    ("pymupdf", "script", "PyMuPDF (Python)"),
    ("reportlab", "script", "ReportLab (Python)"),
    ("itext", "script", "iText"),
    ("pdfsharp", "script", "PDFsharp"),
    ("pdftk", "script", "pdftk"),
    ("qpdf", "script", "qpdf"),
    ("pdf-lib", "script", "pdf-lib (JavaScript)"),
    ("fpdf", "script", "FPDF"),
    ("tcpdf", "script", "TCPDF"),
    ("microsoft: print to pdf", "print", "Microsoft Print to PDF"),
    ("quartz pdfcontext", "print", "Apple Preview / Print"),
    ("skia/pdf", "print", "Chrome “Save as PDF”"),
    ("ghostscript", "print", "Ghostscript"),
    ("camscanner", "scan", "CamScanner"),
    ("adobe scan", "scan", "Adobe Scan"),
    ("genius scan", "scan", "Genius Scan"),
    ("canva", "design", "Canva"),
    ("google", "design", "Google Slides / Docs"),
    ("powerpoint", "design", "Microsoft PowerPoint"),
    ("microsoft® word", "design", "Microsoft Word"),
    ("microsoft word", "design", "Microsoft Word"),
    ("libreoffice", "design", "LibreOffice"),
    ("openoffice", "design", "OpenOffice"),
    ("wps", "design", "WPS Office"),
    ("illustrator", "design", "Adobe Illustrator"),
    ("indesign", "design", "Adobe InDesign"),
    ("inkscape", "design", "Inkscape"),
    ("adobe pdf library", "design", "Adobe PDF Library"),
]

IMAGE_EDITORS = [
    "photoshop", "lightroom", "gimp", "picsart", "snapseed", "canva", "photodirector",
    "pixlr", "fotor", "remini", "meitu", "polarr", "vsco", "paint.net", "paintshop",
    "affinity", "photopea", "inshot", "faceapp", "photoroom", "airbrush", "ibis",
    "procreate", "pixelmator", "luminar", "krita", "microsoft photos", "photos legacy",
]

AI_MARKERS = [
    "trainedalgorithmicmedia", "compositewithtrainedalgorithmicmedia", "c2pa", "openai",
    "chatgpt", "dall-e", "dall·e", "gpt-4o", "gpt-image", "gemini", "imagen", "synthid",
    "midjourney", "stable diffusion", "stablediffusion", "firefly", "ideogram",
    "leonardo.ai", "bing image creator", "microsoft designer", "grok", "flux",
]

# Output sizes of popular AI image generators. On its own this proves nothing.
AI_SIZES = {(1024, 1024), (1536, 1024), (1024, 1536), (1792, 1024), (1024, 1792),
            (1344, 768), (768, 1344), (1216, 832), (832, 1216), (1152, 896), (896, 1152),
            (2048, 2048), (1536, 1536)}

BASE14 = {"helvetica", "helvetica-bold", "helvetica-oblique", "helvetica-boldoblique",
          "times-roman", "times-bold", "times-italic", "times-bolditalic", "courier",
          "courier-bold", "courier-oblique", "courier-boldoblique", "symbol", "zapfdingbats"}

OVERLAY_ANNOTS = {"FreeText", "Stamp", "Square", "Circle", "Ink", "Line", "Polygon",
                  "PolyLine", "Text", "Caret", "Redact", "Widget"}


def classify_tool(s: str | None) -> tuple[str, str] | None:
    if not s:
        return None
    low = s.lower()
    for needle, cat, label in KNOWN_TOOLS:
        if needle in low:
            return cat, label
    return "other", s.strip()[:60]


def parse_pdf_date(s: str | None) -> datetime | None:
    if not s:
        return None
    m = re.match(r"D:(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?", s)
    if not m:
        return None
    parts = [int(p) if p else 1 for p in m.groups()]
    try:
        return datetime(parts[0], parts[1] or 1, parts[2] or 1, parts[3] if m.group(4) else 0,
                        parts[4] if m.group(5) else 0, parts[5] if m.group(6) else 0)
    except ValueError:
        return None


# ----------------------------------------------------------------------------
# Extraction
# ----------------------------------------------------------------------------
def c2pa_summary(raw: bytes) -> dict | None:
    """Read the human-readable parts of C2PA "Content Credentials" (the provenance
    record that ChatGPT, Gemini, Firefly and others embed in generated images)."""
    start = raw.find(b"jumb")
    if start < 0 or raw.find(b"c2pa", start, start + 4096) < 0:
        return None
    blob = raw[start:start + 200_000]
    strings = [s.decode("latin-1") for s in re.findall(rb"[ -~]{4,120}", blob)]
    low = " ".join(strings).lower()
    out = {"strings": strings[:400]}
    m = re.search(r"(openai media service api|adobe firefly|google|microsoft|midjourney|"
                  r"stability|meta ai|bing)", low)
    if m:
        out["generator"] = m.group(1)
    names = {"chatgpt": "ChatGPT", "gpt-image": "gpt-image", "dall-e": "DALL-E", "firefly": "Firefly",
             "gemini": "Gemini", "imagen": "Imagen", "copilot": "Copilot", "midjourney": "Midjourney"}
    agents = [label for key, label in names.items() if key in low]
    if agents:
        out["software"] = agents
    if "trainedalgorithmicmedia" in low:
        out["digital_source"] = "trainedAlgorithmicMedia (AI-generated)"
    when = re.findall(r"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d", " ".join(strings))
    if when:
        out["when"] = when[0]
    return out


def extract_pdf(doc, raw: bytes) -> dict:
    page = doc[0]
    info = {k: (v or "") for k, v in (doc.metadata or {}).items()}
    xmp = doc.get_xml_metadata() or ""
    xmp_tools = re.findall(r"<(?:xmp:CreatorTool|pdf:Producer|stEvt:softwareAgent)>([^<]+)<", xmp)
    xmp_tools += re.findall(r"(?:CreatorTool|Producer|softwareAgent)=\"([^\"]+)\"", xmp)
    fonts = []
    for f in page.get_fonts(full=True):
        basefont = f[3] or ""
        prefix, base = (basefont.split("+", 1) if re.match(r"^[A-Z]{6}\+", basefont)
                        else ("", basefont))
        fonts.append({"name": basefont, "base": base, "prefix": prefix,
                      "embedded": f[1] not in ("n/a", ""), "type": f[2]})
    annots = []
    for a in page.annots() or []:
        annots.append({"type": a.type[1], "rect": list(a.rect)})
    text = page.get_text().strip()
    return {
        "format": "pdf",
        "pdf_version": info.get("format", ""),
        "producer": info.get("producer", ""), "creator": info.get("creator", ""),
        "author": info.get("author", ""), "title": info.get("title", ""),
        "subject": info.get("subject", ""), "keywords": info.get("keywords", ""),
        "creation_date": info.get("creationDate", ""), "mod_date": info.get("modDate", ""),
        "xmp_tools": sorted(set(t.strip() for t in xmp_tools if t.strip())),
        "xmp_history": re.findall(r"stEvt:action[>=]\"?([a-zA-Z]+)", xmp),
        "page_count": doc.page_count,
        "page_size": [round(page.rect.width, 1), round(page.rect.height, 1)],
        "fonts": fonts,
        "image_count": len(page.get_images(full=True)),
        "annotations": annots,
        "has_text_layer": bool(text),
        "text_chars": len(text),
        "save_layers": raw.count(b"%%EOF"),
        "has_javascript": b"/JavaScript" in raw or b"/JS " in raw,
        "encrypted": bool(doc.is_encrypted),
        "file_size": len(raw),
    }


def extract_image(im: Image.Image, raw: bytes) -> dict:
    exif = {}
    try:
        ex = im.getexif()
        for k, v in ex.items():
            exif[ExifTags.TAGS.get(k, str(k))] = v
        try:
            for k, v in ex.get_ifd(0x8769).items():
                exif[ExifTags.TAGS.get(k, str(k))] = v
        except Exception:
            pass
    except Exception:
        pass

    def s(v):
        if isinstance(v, bytes):
            v = v.decode("latin-1", "ignore")
        return str(v).replace("\x00", "").strip()[:200]

    exif = {k: s(v) for k, v in exif.items()
            if k in {"Software", "Make", "Model", "DateTime", "DateTimeOriginal", "ImageDescription",
                     "UserComment", "Artist", "HostComputer", "LensModel", "ProcessingSoftware"}}
    meta_blobs = []
    xmp = im.info.get("xmp") or im.info.get("XML:com.adobe.xmp") or b""
    if isinstance(xmp, str):
        xmp = xmp.encode("utf-8", "ignore")
    meta_blobs.append(xmp)
    for key, val in im.info.items():
        if key in ("icc_profile", "exif", "xmp", "XML:com.adobe.xmp"):
            continue
        if isinstance(val, (str, bytes)):
            meta_blobs.append(val.encode("utf-8", "ignore") if isinstance(val, str) else val)
    for marker, payload in getattr(im, "applist", []) or []:
        if marker in ("APP11", "COM", "APP1", "APP13"):
            meta_blobs.append(payload)
    c2pa = c2pa_summary(raw)
    if c2pa:
        meta_blobs.append(b"c2pa " + " ".join(c2pa.get("strings", [])).encode())
    blob = b" ".join(b if isinstance(b, bytes) else str(b).encode() for b in meta_blobs).lower()
    blob += (" ".join(exif.values())).lower().encode("utf-8", "ignore")
    ai = sorted({m for m in AI_MARKERS if m.encode() in blob})
    xmp_s = xmp.decode("utf-8", "ignore")
    xmp_tools = re.findall(r"(?:CreatorTool|softwareAgent)(?:>|=\")([^<\"]+)", xmp_s)
    icc_desc = ""
    icc = im.info.get("icc_profile")
    if icc:
        m = re.search(rb"desc.{8}([ -~]{4,60})", icc)
        icc_desc = m.group(1).decode("latin-1", "ignore") if m else "present"
    quality = None
    if im.format == "JPEG":
        try:
            q0 = list(im.quantization[0])
            quality = int(max(1, min(100, 100 - (sum(q0[:16]) / 16 - 1) * 4)))
        except Exception:
            quality = None
    return {
        "c2pa": {k: v for k, v in (c2pa or {}).items() if k != "strings"} or None,
        "format": (im.format or "image").lower(),
        "width": im.size[0], "height": im.size[1], "mode": im.mode,
        "exif": exif, "xmp_tools": sorted(set(xmp_tools)), "ai_markers": ai,
        "icc_profile": icc_desc, "jpeg_quality_estimate": quality,
        "is_screenshot": "screenshot" in blob.decode("latin-1", "ignore"),
        "file_size": len(raw),
    }


# ----------------------------------------------------------------------------
# Learning what genuine files look like
# ----------------------------------------------------------------------------
def tools_of(meta: dict) -> list[tuple[str, str]]:
    out = []
    for s in [meta.get("producer"), meta.get("creator"), *meta.get("xmp_tools", []),
              meta.get("exif", {}).get("Software")]:
        t = classify_tool(s)
        if t and t not in out:
            out.append(t)
    return out


def learn_profile(metas: list[dict], recipient_names: list[str]) -> dict:
    pdfs = [m for m in metas if m["format"] == "pdf"]
    prof = {
        "kinds": sorted({m["format"] for m in metas}),
        "all_pdf": bool(metas) and len(pdfs) == len(metas),
        "tools": sorted({label for m in metas for _, label in tools_of(m)}),
        "tool_cats": sorted({cat for m in metas for cat, _ in tools_of(m)}),
    }
    if pdfs:
        prof.update({
            "page_sizes": sorted({tuple(m["page_size"]) for m in pdfs}),
            "font_bases": sorted({f["base"] for m in pdfs for f in m["fonts"]}),
            "font_prefixes": sorted({f["prefix"] for m in pdfs for f in m["fonts"] if f["prefix"]}),
            "max_save_layers": max(m["save_layers"] for m in pdfs),
            "text_layer": all(m["has_text_layer"] for m in pdfs),
            "has_producer_or_creator": all(m["producer"] or m["creator"] for m in pdfs),
            "has_mod_date": any(m["mod_date"] for m in pdfs),
            "annotations": any(m["annotations"] for m in pdfs),
        })
        titled = [(m["title"], n) for m, n in zip(metas, recipient_names) if m["format"] == "pdf"]
        prof["title_holds_name"] = bool(titled) and all(
            t and n and name_match(n, t) >= 0.99 for t, n in titled)
    return prof


# ----------------------------------------------------------------------------
# Analysis -> flags
# ----------------------------------------------------------------------------
def flag(code, severity, weight, title, detail, category="metadata", boxes=None):
    return {"code": code, "severity": severity, "weight": weight, "title": title,
            "detail": detail, "category": category, "boxes": boxes or []}


def analyse(meta: dict, profile: dict | None, visible_name: str | None,
            submitter: str | None) -> list[dict]:
    """Return metadata flags. ``profile`` is the genuine-sample profile of the matched
    event, or None when the certificate does not match any registered event."""
    if meta["format"] == "pdf":
        return _analyse_pdf(meta, profile, visible_name, submitter)
    return _analyse_image(meta, profile)


def _looks_like_person(title: str) -> bool:
    words = [w for w in re.findall(r"[A-Za-z]+", title) if len(w) >= 2]
    generic = {"certificate", "participation", "untitled", "presentation", "document",
               "copy", "of", "orientation", "workshop", "event"}
    return 1 <= len([w for w in words if w.lower() not in generic]) <= 5 and len(words) <= 8


def _analyse_pdf(meta, prof, visible_name, submitter):
    flags = []
    genuine_tools = set(prof.get("tools", [])) if prof else set()
    genuine_label = ", ".join(sorted(genuine_tools)) or "the club's design tool"
    for cat, label in tools_of(meta):
        if label in genuine_tools:
            continue
        if cat in ("editor", "script"):
            what = ("a Python/programming library — someone ran code on this file"
                    if cat == "script" else "a PDF editor that can change text")
            flags.append(flag("META_EDIT_TOOL", "high", 35 if prof else 25,
                              f"Last saved with {label}",
                              f"The file's metadata says it was produced by {label}, {what}."
                              + (f" Genuine certificates for this event come straight from {genuine_label}."
                                 if prof else "")))
        elif cat in ("converter", "print", "scan"):
            flags.append(flag("META_REPROCESSED", "medium", 20 if prof else 10,
                              f"Re-processed with {label}",
                              f"This copy went through {label} after it was made, which rebuilds the file."
                              + (f" Genuine certificates for this event come straight from {genuine_label}."
                                 if prof else " Ask the student for the original download.")))
        elif cat in ("design", "other") and prof and genuine_tools:
            flags.append(flag("META_OTHER_TOOL", "medium", 20, f"Made with {label}",
                              f"Genuine certificates for this event were produced by {genuine_label}, "
                              f"this one by {label}."))

    if prof and prof.get("has_producer_or_creator") and not (meta["producer"] or meta["creator"] or meta["title"]):
        flags.append(flag("META_WIPED", "medium", 15, "Metadata wiped",
                          "Every genuine copy carries its creator details; this file has none. "
                          "Saving through screenshots, image converters or 'clean' tools strips them."))

    if meta["save_layers"] > max(1, prof.get("max_save_layers", 1) if prof else 1):
        flags.append(flag("META_INCREMENTAL", "high", 30, "Edited after it was first saved",
                          f"The PDF contains {meta['save_layers']} save layers. Each extra layer is a "
                          "later change appended on top of the original file."))

    fonts = meta["fonts"]
    bases = {f["base"] for f in fonts}
    if prof and prof.get("font_bases"):
        foreign = sorted(b for b in bases if b not in set(prof["font_bases"]))
        if foreign:
            flags.append(flag("META_FOREIGN_FONT", "high", 35, "Font that genuine copies never use",
                              f"Contains {', '.join(foreign)}. Genuine certificates for this event only use "
                              f"{', '.join(prof['font_bases'][:6])}. New fonts appear when text is added or retyped."))
    prefixes = {f["prefix"] for f in fonts if f["prefix"]}
    genuine_prefixes = set(prof.get("font_prefixes", [])) if prof else set()
    if len(prefixes) > 1 and not (prefixes <= genuine_prefixes and len(genuine_prefixes) > 1):
        flags.append(flag("META_MIXED_FONT_SUBSETS", "high", 30, "Text embedded by two different programs",
                          f"Fonts carry different subset tags ({', '.join(sorted(prefixes))}). One program "
                          "made the file and another added text later."))
    loose = sorted(f["base"] for f in fonts if not f["embedded"] and f["base"].lower() in BASE14)
    if loose and not (prof and set(loose) <= set(prof.get("font_bases", []))):
        flags.append(flag("META_EDITOR_FONT", "medium", 20, "Typical PDF-editor font",
                          f"Uses non-embedded {', '.join(loose)}, the default font of most PDF editors' "
                          "text boxes."))

    overlays = [a["type"] for a in meta["annotations"] if a["type"] in OVERLAY_ANNOTS]
    if overlays and not (prof and prof.get("annotations")):
        flags.append(flag("META_OVERLAY", "high", 35, "Content laid on top of the page",
                          f"The page has {len(overlays)} annotation(s) ({', '.join(sorted(set(overlays)))}) "
                          "drawn over it — a common way to cover a name and type a new one."))

    if prof and prof.get("text_layer") and not meta["has_text_layer"]:
        flags.append(flag("META_FLATTENED", "medium", 20, "Flattened into a picture",
                          "Genuine certificates for this event have real, selectable text. This copy is only "
                          "an image inside a PDF, which hides how it was made."))

    if prof and prof.get("page_sizes"):
        w, h = meta["page_size"]
        if not any(abs(w - a) / a < 0.01 and abs(h - b) / b < 0.01 for a, b in prof["page_sizes"]):
            a, b = prof["page_sizes"][0]
            flags.append(flag("META_PAGE_SIZE", "medium", 15, "Different page size",
                              f"Page is {w:g}×{h:g} pt; genuine copies are {a:g}×{b:g} pt. "
                              "The file was rebuilt rather than downloaded from the club."))

    mod = parse_pdf_date(meta["mod_date"])
    if mod and prof and not prof.get("has_mod_date"):
        flags.append(flag("META_MODIFIED", "low", 10, "Has a modification timestamp",
                          f"Modified on {mod:%d %b %Y, %H:%M} UTC. Genuine copies carry no modification date."))

    title = (meta.get("title") or "").strip()
    if title and visible_name and _looks_like_person(title):
        same = max(name_match(visible_name, title), name_match(title, visible_name))
        if same < 0.5 and name_tokens(title):
            expected = bool(prof and prof.get("title_holds_name"))
            flags.append(flag("META_TITLE_OTHER_PERSON", "high" if expected else "medium",
                              45 if expected else 25,
                              "File was made for someone else",
                              f"The PDF's internal title is “{title}”, but the certificate shows "
                              f"“{visible_name}”. The club's tool stores each recipient's name in the "
                              "title, so this was most likely made by editing another student's certificate."
                              if expected else
                              f"The PDF's internal title is “{title}”, but the certificate shows "
                              f"“{visible_name}”."))
    return flags


def _analyse_image(meta, prof):
    flags = []
    sw = " ".join([meta["exif"].get("Software", ""), meta["exif"].get("ProcessingSoftware", ""),
                   *meta.get("xmp_tools", [])]).lower()
    editors = sorted({e for e in IMAGE_EDITORS if e in sw})
    if editors:
        flags.append(flag("IMG_EDITOR", "high", 30, "Saved by a photo editor",
                          f"The image's metadata names {', '.join(editors)} as the software that saved it."))
    if meta.get("ai_markers"):
        c = meta.get("c2pa") or {}
        bits = []
        if c.get("software"):
            bits.append("made with " + " / ".join(c["software"]))
        if c.get("generator"):
            nice = {"openai media service api": "OpenAI", "adobe firefly": "Adobe Firefly", "google": "Google",
                    "microsoft": "Microsoft", "midjourney": "Midjourney", "stability": "Stability AI",
                    "meta ai": "Meta AI", "bing": "Microsoft Bing"}
            bits.append(f"by {nice.get(c['generator'], c['generator'])}")
        if c.get("when"):
            bits.append(f"on {c['when'].replace('T', ' at ')}")
        detail = ("The image carries C2PA Content Credentials saying it was AI-generated"
                  + (" (" + ", ".join(bits) + ")" if bits else "") + "." if c else
                  f"Found AI provenance markers in the file: {', '.join(meta['ai_markers'])}.")
        flags.append(flag("IMG_AI_MARKER", "high", 60, "Generated by an AI image tool", detail))
    if meta.get("is_screenshot"):
        flags.append(flag("IMG_SCREENSHOT", "info", 5, "This is a screenshot",
                          "The file is a screenshot, not the original certificate. Ask for the original "
                          "download if anything else looks off."))
    if (meta["width"], meta["height"]) in AI_SIZES:
        flags.append(flag("IMG_AI_SIZE", "low", 5, "Size typical of AI image tools",
                          f"The image is exactly {meta['width']}×{meta['height']} px, a size AI image "
                          "generators output. Weak hint on its own."))
    if prof and prof.get("all_pdf"):
        flags.append(flag("IMG_NOT_ORIGINAL", "info", 5, "Image instead of the original PDF",
                          "Genuine certificates for this event are PDFs; this was submitted as a picture, "
                          "which carries far less file history. Ask for the original download if in doubt."))
    return flags

# How detection works

Every certificate goes through the same pipeline:

```mermaid
flowchart TD
    A[Upload: PDF / JPG / PNG] --> B[Ingest<br/>render page, read text layer,<br/>OCR, trim black borders,<br/>fix rotation, read metadata]
    B --> Q{Signed CertiGuard<br/>QR code?}
    Q -->|valid| E[Event known]
    Q -->|forged| X[Flag: forged QR]
    Q -->|none| M[Identify event<br/>wording + look + colours + layout]
    X --> M
    M -->|no match| U[Event not registered<br/>metadata checks only]
    M -->|match| AL[Align with genuine reference<br/>SIFT + RANSAC homography]
    E --> AL
    AL --> D1[Fixed design<br/>pixel comparison]
    AL --> D2[Wording<br/>positional OCR comparison]
    AL --> D3[Name fields<br/>font, lettering, patch, words around]
    B --> D4[Metadata forensics<br/>vs. genuine profile]
    D1 & D2 & D3 & D4 --> I[Identity<br/>name / USN vs. student]
    U --> I
    I --> S[Risk score, verdict,<br/>evidence image, explanation]
```

## 1. Learning an event: the fingerprint

A club head uploads 2–4 genuine certificates, ideally for different recipients and one of each variant (Participant, Winner…). `engine/fingerprint.py`:

1. **Pick a reference**: the best-quality sample, preferring a PDF with a text layer.
2. **Align** every other sample to it (identical page size: exact; otherwise SIFT keypoints + RANSAC homography).
3. **Variable fields** are wherever the genuine samples differ from each other, plus any text that holds a recipient's name or a USN (`1AB23CD456`, `1AB23CD456-T`…). Name boxes are widened so longer and shorter names still fall inside. Everything else is the **fixed design**.
4. **Expected wording**: OCR words outside the variable fields that appear in *every* sample, plus where each one sits on the page.
5. **Lettering profile** for each name field: letter height, stroke thickness relative to height, ink colour (CIE Lab), vertical position, letter width, paper colour behind the letters, the words that always surround the name ("Bearing … and the USN …"), and punctuation such as brackets. For PDFs it also records the exact font name, size and colour of the name.
6. **Metadata profile**: software (Producer/Creator/XMP), fonts and their subset tags, page size, save layers, whether there is a text layer, whether the PDF title holds the recipient's name, whether files carry a modification date.
7. **Recognition data**: a 256-bit perceptual hash of the design with the names painted out, and a hue/saturation histogram.

The sample files are SHA-256 hashed and the set is sealed with a **manifest hash**. `GET /api/events/{id}/integrity` re-hashes them to prove the reference set was not swapped.

`GET /api/events/{id}/preview.png` shows the learned design with the name fields shaded.

## 2. Which event is this?

A class batch mixes events, so each file is identified first (`engine/match.py`):

| Signal | Weight | Notes |
|---|---|---|
| Wording | 0.35 | Share of the event's distinctive words found. Words shared by many events, like "OSCode Week", count less (IDF weighting), so designs reused for several events are still told apart |
| Look | 0.20 | Perceptual hash with the name area painted out |
| Colours | 0.10 | Hue/saturation histogram correlation |
| Aspect ratio | 0.05 | |
| Layout | 0.30 | SIFT keypoints that line up with the reference (top 3 candidates only) |

The match is accepted at a score ≥ 0.45 with enough wording *and* layout agreement. A blurry copy whose wording OCR cannot read is still accepted if the design match is strong and no other registered event shares that design. Otherwise the result is **Event not registered**. If the design is a known one but the wording isn't, the app says so ("uses the *X* design but different wording").

## 3. The checks

Each check produces *flags*. A flag has a code, a severity, a **weight** (its contribution to risk), a plain-English explanation and, where it applies, boxes drawn on the evidence image.

### Metadata forensics (`engine/metadata.py`)

Most students who edit a certificate never clean its metadata.

| Code | Weight | What it means |
|---|---|---|
| `META_TITLE_OTHER_PERSON` | 45 | The PDF's internal title names a different person than the one printed. Mail-merge tools (Google Slides add-ons) store each recipient's name in the title, so an edited copy still names the original owner |
| `META_EDIT_TOOL` | 35 (25*) | Producer/Creator is a PDF editor (Smallpdf, Sejda, Acrobat, Foxit…) or a programming library (pypdf, PyMuPDF, ReportLab…) |
| `META_FOREIGN_FONT` | 35 | A font that no genuine copy of this event uses, so text was added or retyped |
| `META_OVERLAY` | 35 | Annotations (text boxes, stamps, rectangles) drawn over the page |
| `META_INCREMENTAL` | 30 | More save layers (`%%EOF`) than genuine copies: changes appended after the original save |
| `META_MIXED_FONT_SUBSETS` | 30 | Fonts carry different subset tags (e.g. `MUFUZY+` and `CKWQUI+`): two programs wrote text into the file |
| `META_REPROCESSED` | 20 (10*) | Went through iLovePDF, "Print to PDF", Preview, CamScanner…, which rebuilds the file |
| `META_OTHER_TOOL` | 20 | Made with different design software than the genuine copies |
| `META_FLATTENED` | 20 | Genuine copies have selectable text; this one is only a picture |
| `META_EDITOR_FONT` | 20 | Non-embedded Helvetica/Times, the default of most PDF editors' text boxes |
| `META_WIPED` | 15 | Creator details stripped |
| `META_PAGE_SIZE` | 15 | Page size differs from genuine copies |
| `META_MODIFIED` | 10 | Carries a modification timestamp that genuine copies don't |
| `IMG_AI_MARKER` | 60 | Image carries AI provenance: **C2PA Content Credentials** (ChatGPT/gpt-image, Gemini, Firefly…) or IPTC `trainedAlgorithmicMedia` |
| `IMG_EDITOR` | 30 | EXIF/XMP names a photo editor (Photoshop, PicsArt, Snapseed, Canva…) |
| `IMG_SCREENSHOT`, `IMG_NOT_ORIGINAL`, `IMG_AI_SIZE` | 5 | Weak hints, shown for context |

\* lower weight when no registered event matched, because there is no genuine profile to compare against.

### Fixed design (`engine/compare.py`, `engine/visual.py`)

After alignment, both images are compared at 800 px width in CIE Lab, after matching brightness and contrast. Differences right on sharp edges are discounted, so re-compression and sub-pixel shifts stay quiet. Name fields are masked out. Changed blobs become red boxes.

| Code | Weight | Trigger |
|---|---|---|
| `DESIGN_CHANGED` | 30 / 40 | Spots of the fixed design differ (> 0.15% / > 0.8% of it) |
| `DESIGN_RECREATED` | 55 | > 6% of the fixed design differs: recreated by hand or regenerated by an AI image tool, which subtly redraws logos, signatures and small text |
| `CROPPED` | 10 | Less than 80% of the design is visible |

### Wording

A word only counts as **changed** if, *at the very spot where every genuine copy prints it*, the submission confidently prints something else. This positional rule keeps OCR slips and reflowed lines from being reported. Ordinals are normalised (`14th` = `14`). Merged or split words ("Dr. Gururaja" vs "GururajaHS") are recognised as OCR variants, not changes.

| Code | Weight | Example |
|---|---|---|
| `TEXT_NUMBER_CHANGED` | 40 | "14" → "16" in the date line |
| `TEXT_WORD_CHANGED` | 25 | "BMSCE" → "BMSCC" |
| `TEXT_MISSING` | 20 | > 40% of the expected words absent |

Wording checks are skipped for copies under 1000 px across (marked *Low-resolution copy*).

### Name fields

| Code | Weight | What is compared |
|---|---|---|
| `NAME_FONT` | 40 | PDF: the name's font is not the one genuine copies use (e.g. Tinos instead of Cinzel) |
| `NAME_SIZE` | 20 | PDF: same font, different point size |
| `NAME_STYLE` | 22 + 6 per difference (≤ 40) | Image: two or more of letter height, stroke weight, letter width, ink colour (ΔE), vertical position, format (brackets) or blank field |
| `NAME_LINE_WORDING` | 30 | The sentence around the name differs (e.g. genuine copies print "Bearing *Name* **and the USN.** …", this one "Bearing *Name* USN - …") |
| `BACKGROUND_PATCH` | 30 | The paper colour right behind the letters differs from its surroundings: the original name was covered with a box and retyped |

The lettering checks measure only the main line of text in each field (the band of rows with the most ink), so stray parts of neighbouring lines don't skew them. If a PDF's name already matches the genuine font and size exactly, the image-based lettering checks are skipped.

### Identity and batch checks (`engine/pipeline.py`)

| Code | Weight | What it means |
|---|---|---|
| `NAME_MISMATCH` | 45 (roster) / 15 (file name) | Certificate made out to someone other than the student who handed it in |
| `USN_MISMATCH` | 40 | USN on the certificate ≠ roster USN (the temporary `-T` suffix is ignored) |
| `DUPLICATE_FILE` | 40 | Byte-identical file handed in by two different students |
| `NAME_NOT_FOUND` | 10 | Unregistered event and the student's name could not be found (may be handwritten) |

### QR codes (`engine/qrcodes.py`)

Each event gets a QR code: `CERTIGUARD|1|<event id>|<HMAC-SHA256 signature>`. Clubs print it on future certificates. A valid QR identifies the event instantly; a QR with a bad signature raises `QR_FORGED` (60).

## 4. Score and verdict (`engine/verdict.py`)

```
risk = 1 − Π (1 − weightᵢ / 100)
```

This treats flags as independent evidence: two medium flags (20 + 20) give 36; one strong (40) plus one medium (20) give 52; many weak hints never add up to certainty.

| Risk | Verdict |
|---|---|
| ≥ 60 | **Likely edited or fake** |
| 30–59 | **Needs a closer look** |
| < 30 | **Matches the genuine certificates** |
| no event matched | **Event not registered** (metadata flags still shown) |

**Optional LLM explanation.** With `LLM_PROVIDER` and `LLM_API_KEY` set, the structured findings are sent to an LLM that writes a two-sentence note for the teacher. It is told never to call a flag proof. The findings themselves are always computed deterministically. The LLM only rephrases them, so it cannot be tricked by text on a certificate into calling a fake genuine.

## 5. Evidence image

Left: the genuine reference with name fields shaded amber. Right: the submission, lined up with it, with **red** boxes where the fixed design differs and **orange** boxes where the name lettering differs. A second copy with names blurred is stored for *Privacy mode*.

## 6. Known blind spots

* A name retyped in **exactly** the same font, size, colour and position, with metadata stripped, passes the design checks. Per-certificate signed QR codes (roadmap) fix this.
* Genuine certificates reissued by a club with a different template will be flagged until the club uploads a sample of that template.
* Phone photos of prints work when the perspective is mild; heavily angled or crumpled photos may fall back to "could not line it up precisely".
* OCR quality limits wording checks on very small or blurry copies.

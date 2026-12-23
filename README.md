# PlagGuard v2.1 — OCR Plagiarism & Collusion Detector

[![Tests](https://github.com/venkatasaidharahasmummadi/ocr-plagiarism-collusion-detector/actions/workflows/tests.yml/badge.svg)](https://github.com/venkatasaidharahasmummadi/ocr-plagiarism-collusion-detector/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Database](https://img.shields.io/badge/Database-SQLite3-003B57?logo=sqlite&logoColor=white)
![OCR](https://img.shields.io/badge/OCR-WinRT%20%7C%20Tesseract-059669)
![License](https://img.shields.io/badge/License-MIT-blue)

A local-first Python plagiarism and exam-collusion checker powered by `shared_ocr` v2.1. It accepts images, `.DOCX`, `.TXT`, `.MD`, and MCQ `.CSV` files, straightens tilted scans with a multi-pass line-order verifier, and detects copying using three complementary signals.

![PlagGuard v2.1 Dashboard Preview](docs/preview.png)

## Screenshots

| Pairwise Similarity Heatmap Matrix | Side-by-Side Highlighted Diff |
|---|---|
| ![Pairwise Matrix](docs/matrix.png) | ![Side-by-Side Diff](docs/diff.png) |

### Wrong-Answer MCQ Collusion Detector
![MCQ Collusion](docs/mcq.png)

---

## Key Features

### 1. Three-Engine Plagiarism & Collusion Detection
- **TF-IDF Cosine Similarity** — Highlights paraphrased/reworded copying with overlapping key vocabulary.
- **Configurable N-Gram Jaccard Overlap (2–5 words)** — Pinpoints exact copy-paste phrases side by side.
- **Shared Wrong-Answer MCQ Collusion Detector** — Flags pairs picking identical wrong MCQ choices (stronger evidence than matching correct answers).

### 2. Cross-Platform Deskew OCR (`shared_ocr` v2.1)
- **Windows:** Native WinRT OCR (`win_ocr.ps1`) with bitmap deskew and contrast retries.
- **Linux / macOS / Docker:** Automatic fallback to the `tesseract` CLI (zero extra Python dependencies) or optional `pytesseract + Pillow`.
- **Line-Order Verification (`layout.py`):** De-rotates word bounding boxes, attaches tiny punctuation, supports 2-column reading order, and flags borderline words for review.
- **Configurable Lexicon (`lexicon.json`):** Uses generic glyph-confusion normalization (`rn↔m`, `0↔o`, `1↔i`, `5↔s`, `7↔t`) plus `difflib` matching against an editable lexicon rather than hardcoded demo lists.
- **Line-by-Line Editor UI:** Inspect numbered lines (`L01`, `L02`…), shift borderline words up/down, and compare verified output against raw OCR lines.

### 3. Practical Inputs, Hardening & Exports
- **Inputs:** Multi-image drag-and-drop, stdlib `.DOCX` parser (`zipfile` + `xml.etree`), `.TXT`, `.MD`, and MCQ `.CSV`.
- **Security hardening:** 12 MB JSON request body limit (`413`), object-type validation (`400`), `os.path.commonpath` static file protection, `html.escape()` in exported HTML reports, parameterized SQLite queries, security headers (`nosniff`, `DENY`, `no-referrer`), and structured `logging`.
- **Exports:** CSV (with reviewer notes), printable HTML report, JSON, single-doc `.TXT`, and MCQ results CSV.

---

## Architecture

```mermaid
flowchart LR
    A[Inputs<br/>JPG/PNG · DOCX · TXT · CSV] --> B[shared_ocr v2.1<br/>WinRT or Tesseract<br/>Deskew + Line Verifier]
    B --> C[TF-IDF Cosine<br/>Meaning Similarity]
    B --> D[N-Gram Jaccard<br/>Exact Phrase Match]
    B --> E[Wrong-Answer<br/>MCQ Collusion]
    C --> F[(SQLite3<br/>plagiarism.db)]
    D --> F
    E --> F
    F --> G[Heatmap · Diff Viewer<br/>HTML / CSV / JSON / TXT]
```

---

## Quick Start

### Option 1: Local Python (Windows / Linux / macOS)
```bash
git clone https://github.com/venkatasaidharahasmummadi/ocr-plagiarism-collusion-detector.git
cd ocr-plagiarism-collusion-detector
python server.py
```
Opens **`http://127.0.0.1:5001`**. On Linux/macOS, install `tesseract-ocr` for offline image OCR.

### Option 2: Docker (Cross-Platform with Tesseract included)
```bash
docker build -t plagguard .
docker run --rm -p 5001:5001 plagguard
```

### Run Unit Tests
```bash
python -m unittest discover -s tests -v
```
GitHub Actions runs this suite automatically on Python 3.10–3.13 on every push and pull request.

---

## Project Structure

```text
ocr-plagiarism-collusion-detector/
├── .github/workflows/tests.yml   # CI matrix (Python 3.10–3.13)
├── Dockerfile                    # Cross-platform image with tesseract-ocr
├── server.py                     # Hardened stdlib REST API (port 5001) & DOCX parser
├── backend/
│   ├── comparator.py             # TF-IDF, N-gram Jaccard, sentence diff & MCQ collusion
│   └── database.py               # SQLite3 CRUD, bulk-approve, decisions & audit log
├── shared_ocr/                   # Vendored copy of deskew-ocr-pipeline v2.1
│   ├── lexicon.json              # Editable OCR reference lexicon
│   ├── pipeline.py               # WinRT / Tesseract CLI / pytesseract adapters
│   ├── layout.py                 # Multi-pass deskew & row-order verifier
│   └── win_ocr.ps1               # Windows Native OCR + bitmap deskew
├── static/                       # Frontend UI (index.html, styles.css, app.js)
├── tests/
│   ├── test_plagiarism.py        # Similarity, MCQ & SQLite tests
│   ├── test_layout_verifier.py   # Deskew, punctuation, 2-col & newline tests
│   └── test_security_and_ocr.py  # Security & cross-platform OCR tests
├── docs/                         # App screenshots
├── CHANGELOG.md
└── LICENSE
```

---

## REST API Overview

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/health` | Health check & `shared_ocr` version |
| `GET` | `/api/state?...` | Full state with live query-param weights & thresholds |
| `POST` | `/api/ocr/extract` | Gemini AI (optional key) or local WinRT/Tesseract OCR |
| `POST` | `/api/extract/docx` | Zero-dependency `.docx` text & paragraph extraction |
| `POST / PUT / DELETE` | `/api/documents[/<id>]` | Add, edit, or delete documents in SQLite3 |
| `POST` | `/api/documents/<id>/tokens/<idx>` | Fix a flagged OCR word & recalculate similarity |
| `POST` | `/api/documents/<id>/approve-all` | Bulk-approve pending OCR flags |
| `POST` | `/api/compare/pair` & `/mcq` | Pair diff or shared wrong-answer MCQ check |
| `POST` | `/api/decisions` | Save `dismissed` / `flagged` decision & reviewer note |
| `GET` | `/api/export/csv\|json\|html\|document/<id>` | Download CSV, JSON, HTML report, or clean `.txt` |

---

## Limitations & Trade-Offs
- Compares within the uploaded class library (no live web crawling).
- Pairwise comparison is `O(N²)`; scaling to thousands of submissions would use **MinHash + LSH** candidate blocking.
- Designed for local/single-reviewer use; cloud multi-tenant deployments should add auth and PostgreSQL.
- `shared_ocr/` is vendored here so cloning works zero-setup; the standalone installable upstream package lives in **`deskew-ocr-pipeline`**.

## Companion Project
- **[CheckMate (`ai-exam-evaluator-checkmate`)](https://github.com/venkatasaidharahasmummadi/ai-exam-evaluator-checkmate)** — Exam answer evaluator using the same `shared_ocr` v2.1 engine.

## Author
**Mummadi Venkata Sai Dharahas** · MIT License

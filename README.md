# PlagGuard v2.0 — OCR Plagiarism & Collusion Detector

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Zero Dependencies](https://img.shields.io/badge/Dependencies-Zero%20(Stdlib)-059669)
![OCR](https://img.shields.io/badge/OCR-shared__ocr%20v2.0%20Deskew-d97706)
![Database](https://img.shields.io/badge/Database-SQLite3-003B57?logo=sqlite&logoColor=white)
![Tests](https://img.shields.io/badge/Unit%20Tests-9%2F9%20Passing-16a34a)
![License](https://img.shields.io/badge/License-MIT-blue)

An offline-first, **zero-dependency Python** plagiarism and exam-collusion checker built by **reusing CheckMate's exact `shared_ocr` v2.0 module**. It accepts **multi-page images, `.DOCX`, `.TXT`, `.MD`, and MCQ `.CSV` files**, automatically straightens tilted photos with a **multi-pass line-order verifier**, and catches copying using **three complementary detection engines**.

![PlagGuard v2.0 Dashboard Preview](docs/preview.png)

---

## Key Features

### 1. Three-Engine Plagiarism & Collusion Detection
- **TF-IDF Cosine Similarity** — Catches *paraphrased / reworded* copying with overlapping key vocabulary.
- **Configurable N-Gram Jaccard Overlap (2–5 words)** — Pinpoints *exact copy-paste* phrases side by side.
- **Shared Wrong-Answer MCQ Collusion Detector** — Flags student pairs picking the **exact same wrong MCQ options** (stronger evidence than matching correct answers).

### 2. Multi-Pass Deskew OCR (`shared_ocr v2.0` — Reused from CheckMate)
- Physically deskews tilted photos (`TextAngle`) and runs contrast-boost retries for faint scans.
- Anchors body words using **local nearest-neighbor Y coordinates**, attaches tiny punctuation cleanly, and runs **up to 5 verification passes** to prevent words from landing on lines above or below.
- Tested against real **straight**, **4.5° tilted**, **-2.8° faint**, and **7.0° tightly-spaced tilted PNGs** with **100% exact line placement**.
- **Line-by-Line Check UI** — Inspect numbered lines (`L01`, `L02`…), nudge any borderline word **↑ Up / ↓ Down** with one click, and compare verified output against raw WinRT lines.

### 3. Practical Inputs, Live Tuning & Exports
- **Inputs:** Multi-image drag-and-drop (JPG/PNG/WebP), zero-dependency **`.DOCX`** parser (`zipfile` + `xml.etree`), `.TXT`, `.MD`, and MCQ **`.CSV` import**.
- **Live Controls:** N-gram size (`2–5`), TF-IDF vs Exact weight split slider, High-Risk threshold slider, ignore common words toggle, layout mode (`Auto`, `Single Column`, `2 Columns`, `Raw`), contrast boost, and flag confidence threshold.
- **Review & Library:** Pairwise heatmap, side-by-side highlighted diff (`Phrases / Shared Words / Clean`), reviewer notes, `Dismiss False Positive / Flag for Review`, **Edit Document Modal**, **Approve All Flags**, search/filter/sort, and SQLite audit log.
- **Exports:** **CSV** (with notes), **Printable HTML Report**, **JSON**, single-doc **`.TXT`**, and MCQ results CSV.

---

## System Architecture

```mermaid
flowchart LR
    A[Inputs<br/>JPG/PNG · DOCX · TXT · CSV] --> B[shared_ocr v2.0<br/>Deskew + 4-Pass Verifier<br/>Line-by-Line ↑/↓ Editor]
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

```bash
# 1. Clone the repository
git clone https://github.com/venkatasaidharahasmummadi/ocr-plagiarism-collusion-detector.git
cd ocr-plagiarism-collusion-detector

# 2. Run the server (auto-seeds demo SQLite DB & opens browser!)
python server.py
```

Open **`http://127.0.0.1:5001`** *(opens automatically on launch)*.

### Run Unit Tests
```bash
python -m unittest discover -s tests -v
```
All **9/9** unit tests pass (`test_plagiarism.py` + `test_layout_verifier.py` covering tilted-page alignment, punctuation attachment, misplaced-word recovery, 2-column order, and newline preservation).

---

## Project Structure

```text
ocr-plagiarism-collusion-detector/
├── server.py                     # REST API server (port 5001), DOCX XML parser & exports
├── backend/
│   ├── comparator.py             # TF-IDF, N-gram Jaccard, sentence diff & MCQ collusion
│   └── database.py               # SQLite3 CRUD, edit, bulk-approve, decisions & audit log
├── shared_ocr/                   # Identical reusable OCR v2.0 module from CheckMate
│   ├── pipeline.py               # OcrPipeline, token flagging & newline-safe builder
│   ├── layout.py                 # Multi-pass deskew & row-order verifier
│   └── win_ocr.ps1               # Windows Native OCR + bitmap deskew & contrast retry
├── static/                       # v2.0 Forensic Crimson UI (index.html, styles.css, app.js)
├── tests/
│   ├── test_plagiarism.py        # 4 comparison, MCQ & SQLite tests
│   └── test_layout_verifier.py   # 5 deskew, punctuation, 2-col & newline tests
└── docs/preview.png              # Dashboard screenshot
```

---

## REST API Overview

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/health` | Health check & `shared_ocr` version |
| `GET` | `/api/state?...` | Full state with live query-param weights & thresholds |
| `POST` | `/api/ocr/extract` | Gemini AI (optional key) or deskewed Windows Native OCR v2.0 |
| `POST` | `/api/extract/docx` | Zero-dependency `.docx` text & paragraph extraction |
| `POST / PUT / DELETE` | `/api/documents[/<id>]` | Add, edit, or delete documents in SQLite3 |
| `POST` | `/api/documents/<id>/tokens/<idx>` | Fix an amber OCR word & recalculate similarity live |
| `POST` | `/api/documents/<id>/approve-all` | Bulk-approve all pending OCR flags |
| `POST` | `/api/compare/pair` & `/mcq` | Detailed pair diff or shared wrong-answer MCQ check |
| `POST` | `/api/decisions` | Save `dismissed` / `flagged` decision & reviewer note |
| `GET` | `/api/export/csv\|json\|html\|document/<id>` | Download CSV, JSON, HTML report, or clean `.txt` |

---

## Engineering Highlights
- **Code Reuse (DRY):** Directly imports CheckMate's `shared_ocr/` package (`from shared_ocr import OcrPipeline`) so improvements benefit both projects with zero duplication.
- **Zero-Dependency Security:** Parameterized SQLite queries prevent SQL injection, and HTML exports escape user content via `html.escape()` to prevent XSS.
- **Local-First Privacy:** Runs 100% locally on `127.0.0.1` unless a teacher explicitly enters an optional Gemini API key.

## Limitations & Roadmap
- Compares within the uploaded class library (no live web crawling).
- Pairwise comparison is `O(N²)`; future scaling would add **MinHash + LSH** candidate indexing.
- Planned: native PDF-to-image rendering, cross-language similarity, and AST-based source-code plagiarism checks.

---

## Companion Project
Built to pair with **[CheckMate (`ai-exam-evaluator-checkmate`)](https://github.com/venkatasaidharahasmummadi/ai-exam-evaluator-checkmate)**, sharing the exact same `shared_ocr/` v2.0 package.

## Author
**Mummadi Venkata Sai Dharahas** · MIT License

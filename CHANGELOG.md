# Changelog

All notable changes to **PlagGuard** are documented here.

## [v2.1.0] — 2026-12-23
### Added
- **Security & API hardening:** 12 MB request body limit (`413`), JSON object validation (`400`), `os.path.commonpath` static path guard, standard security headers (`nosniff`, `DENY`, `no-referrer`), and structured Python `logging`.
- **Cross-platform OCR (`shared_ocr` v2.1.0):** Added zero-Python-dependency `tesseract` CLI fallback for Linux/macOS/Docker, plus externalized `shared_ocr/lexicon.json` with glyph-skeleton + `difflib` matching.
- **CI & Containers:** Added GitHub Actions test workflow (Python 3.10–3.13), `Dockerfile`, `.dockerignore`, `NO_BROWSER` / `HOST` env-var support, and `tests/test_security_and_ocr.py`.

### Fixed
- Surfaced structured `warning` field when `/api/ocr/extract` falls back to text mode because no local OCR backend is available.

## [v2.0.0] — 2026-12-22
### Added
- **Multi-Pass Deskew OCR (`shared_ocr v2.0.0`)** — physically rotates tilted photos (`TextAngle`), runs grayscale contrast retries for faint scans, and verifies every word against lines above/below (up to 5 passes). Tested cleanly up to **7.0° tilt**.
- **Line-by-Line Check UI** — numbered editable lines (`L01`, `L02`…), one-click **↑ Up / ↓ Down** word buttons, and **Compare Raw Lines** side-by-side view.
- **Expanded Inputs:** multi-file drag-and-drop (`JPG/PNG/WebP`), zero-dependency **`.DOCX`** XML parser (`zipfile` + `xml.etree`), `.TXT`, `.MD`, and MCQ **`.CSV` import**.
- **Live Controls & Exports:** configurable N-gram size (`2–5`), TF-IDF vs Exact weight slider, High-Risk slider, Edit Document modal, Approve All Flags, reviewer notes, printable **HTML Report**, single-doc **`.TXT`**, **CSV**, **JSON**, and MCQ results CSV.
- Automatic browser launch on startup + `?tab=` URL deep-linking (`matrix`, `diff`, `mcq`, `docs`).
- 5 new automated layout verification tests (`tests/test_layout_verifier.py` — **9/9 total passing**).

### Fixed
- Preserved newlines and paragraph structure inside `tokens_to_text()`.
- Fixed strict horizontal overlap rejection that previously split slightly touching words into single-word orphan lines.

## [v1.0.0] — 2026-12-21
### Added
- Initial release reusing CheckMate's exact `shared_ocr/` module.
- Pairwise similarity heatmap matrix combining TF-IDF cosine similarity and 3-gram Jaccard overlap.
- Side-by-side diff viewer, shared wrong-answer MCQ collusion detector, SQLite3 persistence (`plagiarism.db`), and 4 unit tests.

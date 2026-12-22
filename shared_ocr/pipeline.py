"""Reusable OCR Pipeline v2.0 (Python).

Built by Mummadi Venkata Sai Dharahas for:
  1. CheckMate — AI-Assisted Exam Answer Evaluator
  2. Plagiarism Checker (reuses this exact module via `from shared_ocr import OcrPipeline`)

v2.0 Enhancements:
  - Structured bounding-box extraction via Windows Native OCR (`win_ocr.ps1 -Json`)
  - Automatic skew detection & multi-pass bitmap deskew + contrast retry
  - Multi-pass geometric row reconstruction (`shared_ocr/layout.py`) to eliminate
    words misplaced onto the line above or below
  - Column-aware reading order (`auto`, `single_column`, `preserve_columns`, `winrt_lines`)
  - Preserves newlines/paragraphs inside `tokens_to_text()`
  - Flags BOTH unclear OCR glyphs AND borderline line-position words for review
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional, Tuple

from .layout import reconstruct_lines

_WIN_OCR_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "win_ocr.ps1")


KNOWN_OCR_ERRORS: Dict[str, Tuple[List[str], str]] = {
    "databa5e": (["database"], 'Digit "5" likely misread from handwritten "s"'),
    "normaiization": (["normalization"], 'Stroke "i" misread from handwritten "l"'),
    "normallzation": (["normalization"], 'Stroke "l" misread from handwritten "i"'),
    "photosynthesls": (["photosynthesis"], 'Cursive "i"/"l" ambiguity'),
    "chlorophyil": (["chlorophyll", "chloroplast"], 'Ending stroke ambiguity ("l"/"i")'),
    "rnitochondria": (["mitochondria"], '"rn" resembles handwritten "m"'),
    "rnultiple": (["multiple"], '"rn" resembles handwritten "m"'),
    "perforrnance": (["performance"], '"rn" resembles handwritten "m"'),
    "algorlthm": (["algorithm"], '"l"/"i" confusion in cursive handwriting'),
    "redundency": (["redundancy"], 'Ambiguous vowel stroke ("e"/"a")'),
    "anornalies": (["anomalies"], '"rn" resembles handwritten "m"'),
    "dependancy": (["dependency"], 'Ambiguous vowel stroke ("a"/"e")'),
    "gradlent": (["gradient"], '"l"/"i" stroke ambiguity'),
    "overfltting": (["overfitting"], '"l"/"i" stroke ambiguity'),
    "acceleratlon": (["acceleration"], '"l"/"i" stroke ambiguity'),
    "rnomentum": (["momentum"], '"rn" resembles handwritten "m"'),
    "enerqy": (["energy"], 'Descender "g" misread as "q"'),
    "voitage": (["voltage"], 'Stroke "l" misread as "i"'),
    "reslstance": (["resistance"], '"l"/"i" stroke ambiguity'),
    "curren7": (["current"], 'Digit "7" misread from crossed "t"'),
    "f0rce": (["force"], 'Digit "0" misread from handwritten "o"'),
    "vel0city": (["velocity"], 'Digit "0" misread from handwritten "o"'),
    "equat1on": (["equation"], 'Digit "1" misread from handwritten "i"'),
    "b00ks": (["books"], 'Zeros "00" likely misread from "oo"'),
    "0f": (["of"], 'Zero "0" likely misread from letter "o"'),
    "acuteangle": (["acute angle"], 'Two handwritten words merged'),
    "lon": (["Long"], 'Possible truncated word "Long"'),
}

SAFE_RN_WORDS = (
    "learn", "return", "pattern", "modern", "kernel",
    "internal", "external", "morning", "corner", "turn", "burn", "earn"
)

PURE_UNITS = {
    "n", "m", "s", "kg", "j", "w", "v", "a", "hz", "pa",
    "ohm", "ohms", "m/s", "m/s2", "m/s^2", "rs", "inr", "%", "c", "k", "cm", "mm", "km"
}


@dataclass
class OcrToken:
    index: int
    token_type: str  # "word" | "space"
    text: str
    original: str
    confidence: float = 0.96
    flagged: bool = False
    needs_approval: bool = False
    status: str = "clean"  # "clean" | "pending" | "approved" | "illegible"
    reason: str = ""
    suggestions: List[str] = None

    def to_dict(self) -> Dict:
        data = asdict(self)
        data["suggestions"] = self.suggestions or []
        return data


@dataclass
class OcrSummary:
    total_words: int
    pending_count: int
    approved_count: int
    illegible_count: int
    avg_confidence: float

    def to_dict(self) -> Dict:
        return asdict(self)


class OcrPipeline:
    """Reusable OCR text extractor, multi-pass layout verifier & confidence-flagging engine."""

    VERSION = "2.0.0"

    def __init__(self, confidence_threshold: float = 0.72) -> None:
        self.confidence_threshold = confidence_threshold

    def extract_from_image_bytes(
        self,
        image_bytes: bytes,
        suffix: str = ".png",
        mode: str = "auto",
        contrast: str = "auto",
        max_passes: int = 4,
    ) -> Dict:
        """Extract text from document images with deskew + multi-pass line-order verification.

        Priority:
          1. Built-in Windows OCR (`Windows.Media.Ocr.OcrEngine` — free, offline, zero installs!)
          2. Optional `pytesseract + Pillow` if installed
        """
        contrast_arg = contrast if contrast in ("auto", "off", "strong") else "auto"
        mode_arg = mode if mode in ("auto", "single_column", "preserve_columns", "winrt_lines") else "auto"

        if os.name == "nt" and os.path.isfile(_WIN_OCR_SCRIPT):
            tmp_path = None
            try:
                ext = suffix if suffix.startswith(".") else "." + suffix
                with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tf:
                    tf.write(image_bytes)
                    tmp_path = tf.name
                proc = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        _WIN_OCR_SCRIPT,
                        "-ImagePath",
                        tmp_path,
                        "-Json",
                        "-Contrast",
                        contrast_arg,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=45,
                )
                if proc.returncode == 0:
                    raw_out = (proc.stdout or "").strip()
                    if raw_out:
                        try:
                            payload = json.loads(raw_out)
                            raw_words = payload.get("words") or []
                            if isinstance(raw_words, dict):
                                raw_words = [raw_words]
                            raw_lines = payload.get("raw_lines") or []
                            if isinstance(raw_lines, str):
                                raw_lines = [raw_lines]
                            layout = reconstruct_lines(
                                raw_words=raw_words,
                                raw_lines=raw_lines,
                                text_angle=payload.get("text_angle"),
                                img_width=float(payload.get("width") or 0.0),
                                img_height=float(payload.get("height") or 0.0),
                                mode=mode_arg,
                                max_passes=max_passes,
                                engine_variant=str(payload.get("variant") or "upscaled"),
                            )
                            text = layout["text"].strip()
                            diag = layout["diagnostics"]
                            note = ""
                            if not text:
                                note = "Image scanned, but no clear readable text was found. Try Contrast = Strong or add a Gemini API key."
                            return {
                                "used_real_ocr": True,
                                "text": text,
                                "raw_lines": raw_lines,
                                "lines": layout["lines"],
                                "uncertain_words": layout["uncertain_words"],
                                "diagnostics": diag,
                                "engine": f"windows-native-ocr ({diag['engine_variant']})",
                                "note": note,
                            }
                        except json.JSONDecodeError:
                            return {
                                "used_real_ocr": True,
                                "text": raw_out,
                                "lines": [
                                    {"index": i + 1, "text": ln, "word_count": len(ln.split()), "uncertain_words": []}
                                    for i, ln in enumerate(raw_out.splitlines()) if ln.strip()
                                ],
                                "uncertain_words": [],
                                "diagnostics": {},
                                "engine": "windows-native-ocr",
                            }
                    return {
                        "used_real_ocr": True,
                        "text": "",
                        "lines": [],
                        "uncertain_words": [],
                        "diagnostics": {},
                        "engine": "windows-native-ocr",
                        "note": "Image scanned, but no clear readable text was found. Try Contrast = Strong or add a Gemini API key.",
                    }
            except Exception:
                pass
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass

        # Optional pytesseract + Pillow fallback
        try:
            import io
            from PIL import Image, ImageOps, ImageEnhance  # type: ignore
            import pytesseract  # type: ignore

            img = Image.open(io.BytesIO(image_bytes))
            img = ImageOps.grayscale(img)
            img = ImageEnhance.Contrast(img).enhance(1.5)
            text = pytesseract.image_to_string(img).strip()
            return {
                "used_real_ocr": True,
                "text": text,
                "lines": [
                    {"index": i + 1, "text": ln, "word_count": len(ln.split()), "uncertain_words": []}
                    for i, ln in enumerate(text.splitlines()) if ln.strip()
                ],
                "uncertain_words": [],
                "diagnostics": {"total_words": len(text.split()), "passes_run": 1, "words_realigned": 0},
                "engine": "pytesseract+Pillow",
            }
        except Exception as exc:
            return {
                "used_real_ocr": False,
                "text": "",
                "lines": [],
                "uncertain_words": [],
                "diagnostics": {},
                "engine": "offline-fallback",
                "note": f"No local OCR engine available ({exc.__class__.__name__}).",
            }

    def tokenize_and_flag(
        self,
        raw_text: str,
        uncertain_layout_words: Optional[List[Dict]] = None,
        confidence_threshold: Optional[float] = None,
    ) -> List[OcrToken]:
        """Split text into tokens, score OCR confidence, and flag unclear/misplaced words."""
        thresh = self.confidence_threshold if confidence_threshold is None else float(confidence_threshold)
        layout_lookup: Dict[str, str] = {}
        for item in (uncertain_layout_words or []):
            w = str(item.get("word", "")).strip().lower()
            if w:
                layout_lookup[w] = str(item.get("note", "Check line placement"))

        parts = re.split(r"(\s+)", str(raw_text or ""))
        tokens: List[OcrToken] = []
        idx = 0

        for part in parts:
            if not part:
                continue
            if part.isspace():
                tokens.append(OcrToken(index=idx, token_type="space", text=part, original=part, confidence=1.0, suggestions=[]))
                idx += 1
                continue

            bare = re.sub(r"^[^a-zA-Z0-9\[\]?~*_]+|[^a-zA-Z0-9\[\]?~*_]+$", "", part).lower()
            is_num = bool(re.fullmatch(r"-?\d+(\.\d+)?", bare))
            is_unit = bare in PURE_UNITS
            is_op = bool(re.fullmatch(r"[=+\-*/^()]+", part))

            conf = 0.96
            reason = ""
            suggestions: List[str] = []

            if bare in KNOWN_OCR_ERRORS:
                conf = 0.42
                suggestions, reason = KNOWN_OCR_ERRORS[bare]
            elif re.search(r"(\[unclear\]|\?{2,}|~+|#{2,}|\*{2,}|_{2,}|€)", part, re.I):
                conf = 0.22
                reason = "Unreadable handwriting or garbled symbol — marked for approval"
                suggestions = ["Mark Illegible"]
            elif not is_num and not is_unit and not is_op and re.search(r"(\d[a-z]{2,}|[a-z]{2,}\d+[a-z]*)", bare) and not re.fullmatch(r"\d+(st|nd|rd|th|cm|mm|km|kg|g|m|s|hr|hrs|min|mins|am|pm|sq|nf|deg|x)", bare):
                conf = 0.48
                reason = "Mixed digits & letters (possible OCR misread)"
                guess = bare.replace("0", "o").replace("1", "i").replace("5", "s").replace("7", "t")
                suggestions = [guess] if guess != bare else ["Review scan"]
            elif not is_num and not is_unit and not is_op and re.search(r"[a-z][0157][a-z]|[a-z][0157]$", bare):
                conf = 0.51
                reason = "Digit mixed inside handwritten word"
                guess = bare.replace("0", "o").replace("1", "i").replace("5", "s").replace("7", "t")
                suggestions = [guess]
            elif not is_num and re.search(r"[a-z]{3,}[A-Z][a-z]{2,}", part):
                conf = 0.58
                reason = "Two words appear merged together"
                spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", part)
                suggestions = [spaced]
            elif bare in ("totalapples", "applesleft", "totalbooks", "totalcost", "totaljourney", "acuteangle"):
                conf = 0.61
                reason = "Two words merged by OCR"
                suggestions = [re.sub(r"(total|apples|acute)", r"\1 ", bare).strip().replace("  ", " ")]
            elif not is_num and re.search(r"([a-z])\1{2,}", bare):
                conf = 0.54
                reason = "Repeated letters detected (smudge/overlap)"
                suggestions = [re.sub(r"([a-z])\1{2,}", r"\1\1", bare)]
            elif (
                not is_num
                and len(bare) >= 6
                and "rn" in bare
                and not any(sw in bare for sw in SAFE_RN_WORDS)
            ):
                conf = 0.63
                reason = 'Possible "rn" → "m" glyph confusion'
                suggestions = [bare.replace("rn", "m")]
            elif re.fullmatch(r"[a-zA-Z]*\?[a-zA-Z]*", bare) and "?" in bare:
                conf = 0.25
                reason = 'Uncertain character marked "?" by OCR'
                suggestions = ["Mark Illegible"]
            elif part.lower() in layout_lookup or bare in layout_lookup:
                conf = 0.66
                reason = layout_lookup.get(part.lower()) or layout_lookup.get(bare) or "Verify line placement"
                suggestions = [part]

            flagged = conf < thresh
            tokens.append(
                OcrToken(
                    index=idx,
                    token_type="word",
                    text=part,
                    original=part,
                    confidence=round(conf, 2),
                    flagged=flagged,
                    needs_approval=flagged,
                    status="pending" if flagged else "clean",
                    reason=reason,
                    suggestions=list(suggestions),
                )
            )
            idx += 1

        return tokens

    @staticmethod
    def tokens_to_text(tokens: List[Dict], exclude_illegible: bool = False) -> str:
        """Rebuild clean text while preserving line breaks & paragraphs!"""
        out: List[str] = []
        for t in tokens:
            if t.get("token_type") != "word":
                out.append(t.get("text", ""))
                continue
            if exclude_illegible and t.get("status") == "illegible":
                continue
            out.append(t.get("text", ""))
        raw = "".join(out)
        # Collapse repeated spaces/tabs inside each line, preserve newlines cleanly
        cleaned_lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in raw.splitlines()]
        # Avoid 3+ blank lines in a row
        result = "\n".join(cleaned_lines)
        result = re.sub(r"\n{3,}", "\n\n", result)
        return result.strip()

    @staticmethod
    def summarize(tokens: List[Dict]) -> OcrSummary:
        words = [t for t in tokens if t.get("token_type") == "word"]
        pending = sum(1 for w in words if w.get("needs_approval") and w.get("status") == "pending")
        approved = sum(1 for w in words if w.get("status") == "approved")
        illegible = sum(1 for w in words if w.get("status") == "illegible")
        if words:
            avg = sum(0.99 if w.get("status") == "approved" else float(w.get("confidence", 0.9)) for w in words) / len(words)
        else:
            avg = 1.0
        return OcrSummary(
            total_words=len(words),
            pending_count=pending,
            approved_count=approved,
            illegible_count=illegible,
            avg_confidence=round(avg, 2),
        )

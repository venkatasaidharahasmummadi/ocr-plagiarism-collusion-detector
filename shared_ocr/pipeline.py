"""Reusable OCR Pipeline v2.1 (Python stdlib core + cross-platform OCR adapters).

Features:
  - Windows Native OCR adapter (`win_ocr.ps1 -Json`) with bitmap deskew & contrast retry
  - Cross-platform Tesseract CLI fallback (`shutil.which("tesseract")`) for Linux/macOS/Docker
  - Optional `pytesseract + Pillow` adapter when installed
  - Multi-pass geometric row reconstruction (`shared_ocr/layout.py`)
  - General OCR anomaly detection (glyph confusion normalization, mixed alpha/digit,
    edit-distance check against a configurable external `lexicon.json`, marker tokens)
  - Structured Python `logging` instead of silent exception swallowing
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

from .layout import reconstruct_lines

logger = logging.getLogger("shared_ocr")

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_WIN_OCR_SCRIPT = os.path.join(_BASE_DIR, "win_ocr.ps1")
_DEFAULT_LEXICON_PATH = os.path.join(_BASE_DIR, "lexicon.json")

PURE_UNITS: Set[str] = {
    "n", "m", "s", "kg", "j", "w", "v", "a", "hz", "pa",
    "ohm", "ohms", "m/s", "m/s2", "m/s^2", "rs", "inr", "%", "c", "k", "cm", "mm", "km",
}

# General OCR glyph substitutions (digit/stroke look-alikes)
_CHAR_CONFUSIONS = str.maketrans({
    "0": "o",
    "1": "i",
    "5": "s",
    "7": "t",
    "|": "l",
})

_DEFAULT_SAFE_RN_WORDS: Tuple[str, ...] = (
    "learn", "return", "pattern", "modern", "kernel",
    "internal", "external", "morning", "corner", "turn", "burn", "earn",
)


def _load_lexicon(path: Optional[str] = None) -> Dict[str, Any]:
    target = path or _DEFAULT_LEXICON_PATH
    try:
        with open(target, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except OSError:
        logger.debug("Optional OCR lexicon not found at %s; using generic heuristics only.", target)
    except json.JSONDecodeError as exc:
        logger.warning("Failed to parse OCR lexicon %s: %s", target, exc)
    return {}


def _canonical_skeleton(word: str) -> str:
    """Fold common OCR stroke look-alikes into a canonical form for fuzzy matching."""
    w = word.lower().replace("rn", "m").replace("vv", "w").replace("cl", "d")
    w = w.translate(_CHAR_CONFUSIONS)
    return w.replace("l", "i").replace("q", "g")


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
    suggestions: Optional[List[str]] = None

    def to_dict(self) -> Dict[str, Any]:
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

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class OcrPipeline:
    """Reusable OCR text extractor, layout verifier & general confidence-flagging engine."""

    VERSION = "2.1.0"

    def __init__(
        self,
        confidence_threshold: float = 0.72,
        lexicon_path: Optional[str] = None,
        extra_reference_words: Optional[List[str]] = None,
    ) -> None:
        self.confidence_threshold = confidence_threshold
        lex = _load_lexicon(lexicon_path)
        refs = [str(w).lower().strip() for w in lex.get("reference_words", []) if str(w).strip()]
        if extra_reference_words:
            refs.extend(str(w).lower().strip() for w in extra_reference_words if str(w).strip())
        self.reference_words: Set[str] = set(refs)
        self._skeleton_index: Dict[str, List[str]] = {}
        for word in sorted(self.reference_words):
            self._skeleton_index.setdefault(_canonical_skeleton(word), []).append(word)

        self.safe_rn_words: Tuple[str, ...] = tuple(
            str(w).lower() for w in (lex.get("safe_rn_words") or _DEFAULT_SAFE_RN_WORDS)
        )
        self.merged_prefixes: Tuple[str, ...] = tuple(
            str(w).lower() for w in lex.get("merged_prefixes", [])
        )
        self.known_overrides: Dict[str, Dict[str, Any]] = {
            str(k).lower(): v for k, v in (lex.get("known_overrides") or {}).items() if isinstance(v, dict)
        }

    def _suggest_from_lexicon(self, bare: str) -> Tuple[List[str], str]:
        """Detect OCR glyph-confusion typos against the configured reference lexicon."""
        if not self.reference_words or len(bare) < 4 or bare in self.reference_words:
            return [], ""
        skel = _canonical_skeleton(bare)
        exact_skel = self._skeleton_index.get(skel)
        if exact_skel:
            return exact_skel[:3], "Possible OCR stroke/glyph substitution matching lexicon term"
        if len(bare) >= 6:
            close = difflib.get_close_matches(bare, sorted(self.reference_words), n=2, cutoff=0.84)
            if close:
                return close, "Close fuzzy match to lexicon term (possible OCR typo)"
        return [], ""

    def _run_windows_ocr(
        self,
        image_bytes: bytes,
        suffix: str,
        mode_arg: str,
        contrast_arg: str,
        max_passes: int,
    ) -> Optional[Dict[str, Any]]:
        if os.name != "nt" or not os.path.isfile(_WIN_OCR_SCRIPT):
            return None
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
            if proc.returncode != 0:
                logger.warning("Windows OCR exited with code %s: %s", proc.returncode, (proc.stderr or "").strip()[:300])
                return None

            raw_out = (proc.stdout or "").strip()
            if not raw_out:
                return {
                    "used_real_ocr": True,
                    "text": "",
                    "lines": [],
                    "uncertain_words": [],
                    "diagnostics": {},
                    "engine": "windows-native-ocr",
                    "note": "Image scanned, but no readable text was detected. Try Contrast = Strong.",
                }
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
                note = "" if text else "Image scanned, but no readable text was detected. Try Contrast = Strong."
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
            except json.JSONDecodeError as exc:
                logger.warning("Windows OCR returned non-JSON output (%s); falling back to raw lines.", exc)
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
        except Exception as exc:
            logger.warning("Windows OCR adapter failed: %s", exc)
            return None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError as exc:
                    logger.debug("Could not delete temp OCR image %s: %s", tmp_path, exc)

    def _run_tesseract_cli(self, image_bytes: bytes, suffix: str) -> Optional[Dict[str, Any]]:
        """Cross-platform zero-Python-dependency fallback using the `tesseract` binary."""
        tesseract_bin = shutil.which("tesseract")
        if not tesseract_bin:
            return None
        tmp_path = None
        try:
            ext = suffix if suffix.startswith(".") else "." + suffix
            with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tf:
                tf.write(image_bytes)
                tmp_path = tf.name
            proc = subprocess.run(
                [tesseract_bin, tmp_path, "stdout", "--psm", "3"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=45,
            )
            if proc.returncode != 0:
                logger.warning("Tesseract CLI exited with code %s: %s", proc.returncode, (proc.stderr or "").strip()[:300])
                return None
            text = (proc.stdout or "").strip()
            lines = [
                {"index": i + 1, "text": ln, "word_count": len(ln.split()), "uncertain_words": []}
                for i, ln in enumerate(text.splitlines()) if ln.strip()
            ]
            return {
                "used_real_ocr": True,
                "text": text,
                "raw_lines": [l["text"] for l in lines],
                "lines": lines,
                "uncertain_words": [],
                "diagnostics": {"total_words": len(text.split()), "total_lines": len(lines), "passes_run": 1, "words_realigned": 0, "engine_variant": "tesseract-cli"},
                "engine": "tesseract-cli",
                "note": "" if text else "Tesseract completed but detected no readable text.",
            }
        except Exception as exc:
            logger.warning("Tesseract CLI adapter failed: %s", exc)
            return None
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError as exc:
                    logger.debug("Could not delete temp Tesseract image %s: %s", tmp_path, exc)

    def extract_from_image_bytes(
        self,
        image_bytes: bytes,
        suffix: str = ".png",
        mode: str = "auto",
        contrast: str = "auto",
        max_passes: int = 4,
    ) -> Dict[str, Any]:
        """Extract text from document images with deskew + layout verification.

        Adapter priority:
          1. Windows Native OCR (`win_ocr.ps1` + `layout.py`) on Windows
          2. `tesseract` CLI (zero Python pip deps — works in Linux/macOS/Docker)
          3. Optional `pytesseract + Pillow` if installed
        """
        contrast_arg = contrast if contrast in ("auto", "off", "strong") else "auto"
        mode_arg = mode if mode in ("auto", "single_column", "preserve_columns", "winrt_lines") else "auto"
        passes = max(1, min(6, int(max_passes or 4)))

        win_res = self._run_windows_ocr(image_bytes, suffix, mode_arg, contrast_arg, passes)
        if win_res is not None:
            return win_res

        cli_res = self._run_tesseract_cli(image_bytes, suffix)
        if cli_res is not None:
            return cli_res

        # Optional pytesseract + Pillow fallback
        try:
            import io
            from PIL import Image, ImageEnhance, ImageOps  # type: ignore
            import pytesseract  # type: ignore

            img = Image.open(io.BytesIO(image_bytes))
            img = ImageOps.grayscale(img)
            img = ImageEnhance.Contrast(img).enhance(1.5)
            text = pytesseract.image_to_string(img).strip()
            lines = [
                {"index": i + 1, "text": ln, "word_count": len(ln.split()), "uncertain_words": []}
                for i, ln in enumerate(text.splitlines()) if ln.strip()
            ]
            return {
                "used_real_ocr": True,
                "text": text,
                "raw_lines": [l["text"] for l in lines],
                "lines": lines,
                "uncertain_words": [],
                "diagnostics": {"total_words": len(text.split()), "total_lines": len(lines), "passes_run": 1, "words_realigned": 0, "engine_variant": "pytesseract"},
                "engine": "pytesseract+Pillow",
            }
        except Exception as exc:
            logger.info("No local OCR backend available (%s); returning offline fallback.", exc.__class__.__name__)
            return {
                "used_real_ocr": False,
                "text": "",
                "lines": [],
                "uncertain_words": [],
                "diagnostics": {},
                "engine": "offline-fallback",
                "note": f"No local OCR engine available ({exc.__class__.__name__}). Install tesseract-ocr or provide an optional Gemini API key.",
            }

    def tokenize_and_flag(
        self,
        raw_text: str,
        uncertain_layout_words: Optional[List[Dict[str, Any]]] = None,
        confidence_threshold: Optional[float] = None,
        word_confidences: Optional[Dict[str, float]] = None,
    ) -> List[OcrToken]:
        """Split text into tokens, score OCR confidence, and flag unclear/misplaced words."""
        thresh = self.confidence_threshold if confidence_threshold is None else float(confidence_threshold)
        layout_lookup: Dict[str, str] = {}
        for item in (uncertain_layout_words or []):
            w = str(item.get("word", "")).strip().lower()
            if w:
                layout_lookup[w] = str(item.get("note", "Check line placement"))
        ext_conf = {str(k).lower(): float(v) for k, v in (word_confidences or {}).items()}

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

            conf = float(ext_conf.get(bare, 0.96))
            reason = ""
            suggestions: List[str] = []

            if bare in self.known_overrides:
                ov = self.known_overrides[bare]
                conf = min(conf, 0.45)
                suggestions = list(ov.get("suggestions", []))
                reason = str(ov.get("reason", "Flagged by OCR lexicon override"))
            elif re.search(r"(\[unclear\]|\?{2,}|~+|#{2,}|\*{2,}|_{2,}|€)", part, re.I):
                conf = min(conf, 0.22)
                reason = "Unreadable handwriting or garbled symbol — marked for approval"
                suggestions = ["Mark Illegible"]
            elif (
                not is_num
                and not is_unit
                and not is_op
                and re.search(r"(\d[a-z]{2,}|[a-z]{2,}\d+[a-z]*)", bare)
                and not re.fullmatch(r"\d+(st|nd|rd|th|cm|mm|km|kg|g|m|s|hr|hrs|min|mins|am|pm|sq|nf|deg|x)", bare)
            ):
                conf = min(conf, 0.48)
                reason = "Mixed digits & letters (possible OCR misread)"
                guess = bare.translate(_CHAR_CONFUSIONS)
                lex_guess, _ = self._suggest_from_lexicon(bare)
                suggestions = lex_guess or ([guess] if guess != bare else ["Review scan"])
            elif not is_num and not is_unit and not is_op and re.search(r"[a-z][0157][a-z]|[a-z][0157]$", bare):
                conf = min(conf, 0.51)
                reason = "Digit mixed inside handwritten word"
                guess = bare.translate(_CHAR_CONFUSIONS)
                suggestions = [guess]
            elif not is_num and re.search(r"[a-z]{3,}[A-Z][a-z]{2,}", part):
                conf = min(conf, 0.58)
                reason = "Two words appear merged together"
                suggestions = [re.sub(r"([a-z])([A-Z])", r"\1 \2", part)]
            elif not is_num and re.search(r"([a-z])\1{2,}", bare):
                conf = min(conf, 0.54)
                reason = "Repeated letters detected (smudge/overlap)"
                suggestions = [re.sub(r"([a-z])\1{2,}", r"\1\1", bare)]
            elif (
                not is_num
                and len(bare) >= 6
                and "rn" in bare
                and not any(sw in bare for sw in self.safe_rn_words)
            ):
                conf = min(conf, 0.63)
                reason = 'Possible "rn" → "m" glyph confusion'
                suggestions = [bare.replace("rn", "m")]
            elif re.fullmatch(r"[a-zA-Z]*\?[a-zA-Z]*", bare) and "?" in bare:
                conf = min(conf, 0.25)
                reason = 'Uncertain character marked "?" by OCR'
                suggestions = ["Mark Illegible"]
            else:
                lex_hits, lex_reason = self._suggest_from_lexicon(bare)
                if lex_hits:
                    conf = min(conf, 0.44)
                    suggestions = lex_hits
                    reason = lex_reason
                elif part.lower() in layout_lookup or bare in layout_lookup:
                    conf = min(conf, 0.66)
                    reason = layout_lookup.get(part.lower()) or layout_lookup.get(bare) or "Verify line placement"
                    suggestions = [part]
                elif bare in ext_conf and conf < thresh:
                    reason = f"Low OCR engine confidence ({round(conf * 100)}%)"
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
    def tokens_to_text(tokens: List[Dict[str, Any]], exclude_illegible: bool = False) -> str:
        """Rebuild clean text while preserving line breaks & paragraphs."""
        out: List[str] = []
        for t in tokens:
            if t.get("token_type") != "word":
                out.append(t.get("text", ""))
                continue
            if exclude_illegible and t.get("status") == "illegible":
                continue
            out.append(t.get("text", ""))
        raw = "".join(out)
        cleaned_lines = [re.sub(r"[ \t]{2,}", " ", ln).strip() for ln in raw.splitlines()]
        result = "\n".join(cleaned_lines)
        result = re.sub(r"\n{3,}", "\n\n", result)
        return result.strip()

    @staticmethod
    def summarize(tokens: List[Dict[str, Any]]) -> OcrSummary:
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

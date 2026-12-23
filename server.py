"""PlagGuard v2.0 — OCR Plagiarism & Collusion Checker REST API Server.

Reuses CheckMate's EXACT shared_ocr/ v2.0 module (deskew + multi-pass line verifier)!
Run: python server.py
Live URL: http://127.0.0.1:5001
"""
from __future__ import annotations

import base64
import csv
import html as html_lib
import io
import json
import logging
import mimetypes
import os
import re
import threading
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List
from urllib.parse import parse_qs, urlparse

from backend.comparator import compare_pair, detect_mcq_collusion
from backend.database import PlagiarismDB
from shared_ocr import OcrPipeline

ROOT = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.realpath(os.path.join(ROOT, "static"))
PORT = int(os.environ.get("PORT", "5001"))
HOST = os.environ.get("HOST", "127.0.0.1")
MAX_BODY_BYTES = 12 * 1024 * 1024  # 12 MB request cap

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("plagguard")


class PayloadTooLargeError(ValueError):
    """Raised when an HTTP request body exceeds MAX_BODY_BYTES."""


def is_safe_static_path(base_dir: str, rel_path: str) -> str | None:
    """Resolve a static file path safely using os.path.commonpath to block traversal."""
    cleaned = rel_path.lstrip("/\\") or "index.html"
    base_real = os.path.realpath(base_dir)
    candidate = os.path.realpath(os.path.normpath(os.path.join(base_real, cleaned)))
    try:
        if os.path.commonpath([base_real, candidate]) != base_real:
            return None
    except ValueError:
        return None
    return candidate if os.path.isfile(candidate) else None

DB = PlagiarismDB()
OCR = OcrPipeline()


def _extract_docx_text(raw_bytes: bytes) -> str:
    """Zero-dependency .docx text extraction using stdlib zipfile + XML parser."""
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        xml_data = zf.read("word/document.xml")
    root = ET.fromstring(xml_data)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs: List[str] = []
    for p in root.findall(".//w:p", ns):
        runs = [t.text for t in p.findall(".//w:t", ns) if t.text]
        line = "".join(runs).strip()
        if line:
            paragraphs.append(line)
    return "\n".join(paragraphs)


def _gemini_ocr(image_b64: str, mime: str, api_key: str) -> Dict[str, Any]:
    b64 = image_b64.split(",", 1)[-1]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={api_key}"
    payload = {
        "contents": [{
            "parts": [
                {
                    "text": (
                        "Transcribe ALL text from this document image faithfully, keeping EVERY line and word "
                        "next to its exact neighboring words in the same horizontal row. Do NOT move words to "
                        "lines above or below. Write [unclear] for genuinely illegible words. Return plain text only."
                    )
                },
                {"inline_data": {"mime_type": mime or "image/jpeg", "data": b64}},
            ]
        }]
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return {"ok": True, "engine": "gemini-vision-ai", "text": data["candidates"][0]["content"]["parts"][0]["text"].strip()}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _parse_compare_opts(params: Dict[str, Any]) -> Dict[str, Any]:
    def _num(val: Any, default: float) -> float:
        try:
            return float(val[0] if isinstance(val, list) else val)
        except (TypeError, ValueError, IndexError):
            return default

    def _bool(val: Any, default: bool) -> bool:
        if val is None:
            return default
        raw = str(val[0] if isinstance(val, list) else val).lower()
        return raw not in ("0", "false", "no", "off")

    return {
        "ngram_size": max(2, min(5, int(_num(params.get("ngram_size"), 3)))),
        "tfidf_weight": max(0.0, min(1.0, _num(params.get("tfidf_weight"), 0.55))),
        "high_threshold": max(15.0, min(95.0, _num(params.get("high_threshold"), 50.0))),
        "mod_threshold": max(5.0, min(80.0, _num(params.get("mod_threshold"), 25.0))),
        "ignore_common": _bool(params.get("ignore_common"), True),
    }


def build_state(opts: Dict[str, Any] | None = None) -> Dict[str, Any]:
    cfg = opts or _parse_compare_opts({})
    docs = DB.list_documents()
    decisions = DB.list_decisions()
    corpus = [d["text"] for d in docs]
    pairs: List[Dict[str, Any]] = []

    for i in range(len(docs)):
        for j in range(i + 1, len(docs)):
            p = compare_pair(
                docs[i],
                docs[j],
                corpus,
                ngram_size=cfg["ngram_size"],
                tfidf_weight=cfg["tfidf_weight"],
                high_threshold=cfg["high_threshold"],
                mod_threshold=cfg["mod_threshold"],
                ignore_common=cfg["ignore_common"],
            )
            dec = decisions.get(p["pair_key"])
            p["decision"] = dec["status"] if dec else "open"
            p["decision_note"] = dec["note"] if dec else ""
            pairs.append(p)

    pairs.sort(key=lambda x: x["combined_pct"], reverse=True)
    high_risk = sum(1 for p in pairs if p["risk"] == "high" and p["decision"] != "dismissed")
    pending_ocr = sum(OCR.summarize(d["tokens"]).pending_count for d in docs)
    avg_sim = round(sum(p["combined_pct"] for p in pairs) / len(pairs), 1) if pairs else 0.0

    doc_payload = []
    for d in docs:
        words = len(re.findall(r"\S+", d["text"]))
        lines = len([ln for ln in d["text"].splitlines() if ln.strip()]) or 1
        doc_payload.append({
            **d,
            "word_count": words,
            "line_count": lines,
            "ocr_summary": OCR.summarize(d["tokens"]).to_dict(),
        })

    return {
        "documents": doc_payload,
        "pairs": pairs,
        "decisions": decisions,
        "audit_log": DB.list_audit_log(25),
        "ocr_version": OCR.VERSION,
        "compare_options": cfg,
        "kpis": {
            "total_docs": len(docs),
            "total_pairs": len(pairs),
            "high_risk_pairs": high_risk,
            "avg_similarity": avg_sim,
            "pending_ocr_flags": pending_ocr,
        },
    }


def _render_html_report(st: Dict[str, Any]) -> str:
    rows = []
    for p in st["pairs"]:
        badge_bg = {"high": "#ffe4e6", "moderate": "#fef3c7", "low": "#d1fae5"}.get(p["risk"], "#f1f5f9")
        badge_fg = {"high": "#9f1239", "moderate": "#92400e", "low": "#065f46"}.get(p["risk"], "#334155")
        rows.append(
            f"<tr><td>{html_lib.escape(p['doc_a']['title'])}<br><small>{html_lib.escape(p['doc_a']['author'])}</small></td>"
            f"<td>{html_lib.escape(p['doc_b']['title'])}<br><small>{html_lib.escape(p['doc_b']['author'])}</small></td>"
            f"<td><strong>{p['combined_pct']}%</strong></td>"
            f"<td>{p['tfidf_pct']}%</td><td>{p['jaccard_pct']}%</td>"
            f"<td><span style='background:{badge_bg};color:{badge_fg};padding:2px 8px;border-radius:99px;font-size:11px;font-weight:700'>{p['risk'].upper()}</span></td>"
            f"<td>{html_lib.escape(p['decision'])}</td></tr>"
        )
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>PlagGuard Report</title>
<style>body{{font-family:Segoe UI,system-ui,sans-serif;padding:28px;color:#18141c}}
h1{{color:#9f1239;margin-bottom:4px}}table{{width:100%;border-collapse:collapse;margin-top:16px;font-size:13px}}
th,td{{border:1px solid #e2e8f0;padding:8px 10px;text-align:left}}th{{background:#1e1726;color:#fff}}
.kpis{{display:flex;gap:14px;margin:14px 0}}.kpi{{background:#faf7f8;border:1px solid #e7e1e4;padding:10px 16px;border-radius:10px}}
small{{color:#64748b}}</style></head><body>
<h1>PlagGuard Plagiarism &amp; Collusion Report</h1>
<p><small>Shared OCR v{st['ocr_version']} &bull; N-gram: {st['compare_options']['ngram_size']} &bull; TF-IDF weight: {int(st['compare_options']['tfidf_weight']*100)}%</small></p>
<div class="kpis">
  <div class="kpi"><strong>{st['kpis']['total_docs']}</strong> Documents</div>
  <div class="kpi"><strong>{st['kpis']['total_pairs']}</strong> Pairs</div>
  <div class="kpi"><strong>{st['kpis']['high_risk_pairs']}</strong> High-Risk</div>
  <div class="kpi"><strong>{st['kpis']['avg_similarity']}%</strong> Avg Similarity</div>
</div>
<table><thead><tr><th>Document A</th><th>Document B</th><th>Combined</th><th>TF-IDF</th><th>N-Gram</th><th>Risk</th><th>Status</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></body></html>"""


class PlagHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _add_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")

    def _send_json(self, payload: Any, status: int = 200) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self._add_security_headers()
        self.end_headers()
        self.wfile.write(raw)

    def _send_download(self, raw: bytes, ctype: str, filename: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(raw)))
        self._add_security_headers()
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> Dict[str, Any]:
        raw_len = self.headers.get("Content-Length", "0") or "0"
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header") from exc
        if length < 0:
            raise ValueError("Negative Content-Length header")
        if length > MAX_BODY_BYTES:
            raise PayloadTooLargeError(f"Request body exceeds {MAX_BODY_BYTES // (1024 * 1024)} MB limit")
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        parsed = json.loads(raw or "{}")
        if not isinstance(parsed, dict):
            raise ValueError("JSON request body must be an object")
        return parsed

    def _serve_static(self, rel: str) -> None:
        if rel in ("", "/"):
            rel = "index.html"
        full = is_safe_static_path(STATIC_DIR, rel)
        if not full:
            return self._send_json({"error": "Not found"}, 404)
        ctype, _ = mimetypes.guess_type(full)
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self._add_security_headers()
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        opts = _parse_compare_opts(qs)

        if path == "/api/health":
            return self._send_json({"status": "ok", "service": "PlagGuard OCR Plagiarism Checker", "ocr_module": "shared_ocr v" + OCR.VERSION})
        if path == "/api/state":
            return self._send_json(build_state(opts))
        if path == "/api/export/json":
            return self._send_download(json.dumps(build_state(opts), indent=2).encode("utf-8"), "application/json", "plagiarism_report.json")
        if path == "/api/export/html":
            return self._send_download(_render_html_report(build_state(opts)).encode("utf-8"), "text/html; charset=utf-8", "plagiarism_report.html")
        if path == "/api/export/csv":
            st = build_state(opts)
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["Doc A", "Author A", "Doc B", "Author B", "TF-IDF %", f"{opts['ngram_size']}-Gram Jaccard %", "Combined %", "Risk", "Decision", "Notes"])
            for p in st["pairs"]:
                w.writerow([p["doc_a"]["title"], p["doc_a"]["author"], p["doc_b"]["title"], p["doc_b"]["author"], p["tfidf_pct"], p["jaccard_pct"], p["combined_pct"], p["risk"], p["decision"], p.get("decision_note", "")])
            return self._send_download(buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8", "plagiarism_report.csv")

        m_exp_doc = re.fullmatch(r"/api/export/document/([^/]+)", path)
        if m_exp_doc:
            doc = DB.get_document(m_exp_doc.group(1))
            if not doc:
                return self._send_json({"error": "Document not found"}, 404)
            safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", doc["title"]).strip("_") or doc["id"]
            content = f"{doc['title']}\nAuthor: {doc['author']}\nID: {doc['id']}\n{'='*40}\n\n{doc['text']}\n"
            return self._send_download(content.encode("utf-8"), "text/plain; charset=utf-8", f"{safe_name}.txt")

        self._serve_static(path)

    def do_DELETE(self) -> None:
        path = urlparse(self.path).path
        m = re.fullmatch(r"/api/documents/([^/]+)", path)
        if m:
            ok = DB.delete_document(m.group(1))
            return self._send_json({"deleted": ok, "state": build_state()}, 200 if ok else 404)
        self._send_json({"error": "Not found"}, 404)

    def do_PUT(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json()
        except PayloadTooLargeError as exc:
            return self._send_json({"error": str(exc)}, 413)
        except Exception as exc:
            logger.warning("Rejected invalid JSON body on PUT %s: %s", path, exc)
            return self._send_json({"error": "Invalid JSON body"}, 400)

        m = re.fullmatch(r"/api/documents/([^/]+)", path)
        if m:
            text = str(body.get("text", "")).strip()
            if not text:
                return self._send_json({"error": "Document text cannot be empty"}, 400)
            updated = DB.update_document(m.group(1), str(body.get("title", "")), str(body.get("author", "")), text)
            if not updated:
                return self._send_json({"error": "Document not found"}, 404)
            return self._send_json({"updated": updated["id"], "state": build_state(_parse_compare_opts(body))})

        self._send_json({"error": "Endpoint not found"}, 404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json()
        except PayloadTooLargeError as exc:
            return self._send_json({"error": str(exc)}, 413)
        except Exception as exc:
            logger.warning("Rejected invalid JSON body on POST %s: %s", path, exc)
            return self._send_json({"error": "Invalid JSON body"}, 400)

        opts = _parse_compare_opts(body)

        if path == "/api/reset":
            DB.seed_demo_data()
            return self._send_json(build_state(opts))

        if path == "/api/extract/docx":
            b64 = str(body.get("file_base64", ""))
            if not b64:
                return self._send_json({"ok": False, "error": "Missing DOCX content"}, 400)
            try:
                raw = base64.b64decode(b64.split(",", 1)[-1])
                txt = _extract_docx_text(raw)
                toks = [t.to_dict() for t in OCR.tokenize_and_flag(txt)]
                return self._send_json({
                    "ok": True,
                    "engine": "docx-xml-parser",
                    "text": txt,
                    "lines": [{"index": i + 1, "text": ln, "word_count": len(ln.split()), "uncertain_words": []} for i, ln in enumerate(txt.splitlines()) if ln.strip()],
                    "tokens": toks,
                    "summary": OCR.summarize(toks).to_dict(),
                    "diagnostics": {"total_words": len(txt.split()), "total_lines": len([l for l in txt.splitlines() if l.strip()]), "passes_run": 1, "words_realigned": 0, "rows_merged": 0, "skew_angle_deg": 0.0, "columns_detected": 1, "engine_variant": "docx"},
                })
            except Exception as exc:
                return self._send_json({"ok": False, "error": f"Could not read DOCX: {exc}"}, 400)

        if path == "/api/ocr/extract":
            img_b64 = str(body.get("image_base64", ""))
            mime = str(body.get("mime_type", "image/png"))
            api_key = str(body.get("api_key", "")).strip()
            fallback = str(body.get("text", ""))
            mode = str(body.get("mode", "auto"))
            contrast = str(body.get("contrast", "auto"))
            max_passes = int(body.get("max_passes", 4) or 4)
            conf_thresh = body.get("confidence_threshold")
            thresh_val = float(conf_thresh) if conf_thresh not in (None, "") else None

            if api_key and img_b64:
                ai_res = _gemini_ocr(img_b64, mime, api_key)
                if ai_res.get("ok"):
                    txt = ai_res["text"]
                    toks = [t.to_dict() for t in OCR.tokenize_and_flag(txt, confidence_threshold=thresh_val)]
                    lines = [{"index": i + 1, "text": ln, "word_count": len(ln.split()), "uncertain_words": []} for i, ln in enumerate(txt.splitlines()) if ln.strip()]
                    return self._send_json({
                        "ok": True,
                        "engine": ai_res["engine"],
                        "text": txt,
                        "lines": lines,
                        "raw_lines": [l["text"] for l in lines],
                        "uncertain_words": [],
                        "tokens": toks,
                        "summary": OCR.summarize(toks).to_dict(),
                        "diagnostics": {"total_words": len(txt.split()), "total_lines": len(lines), "passes_run": 1, "words_realigned": 0, "rows_merged": 0, "skew_angle_deg": 0.0, "engine_variant": "gemini-vision"},
                    })
                return self._send_json({"ok": False, "error": ai_res.get("error", "AI OCR failed")}, 400)

            if img_b64:
                ext = ".jpg" if ("jpeg" in mime or "jpg" in mime) else (".webp" if "webp" in mime else ".png")
                try:
                    raw = base64.b64decode(img_b64.split(",", 1)[-1])
                    res = OCR.extract_from_image_bytes(raw, suffix=ext, mode=mode, contrast=contrast, max_passes=max_passes)
                    if res.get("used_real_ocr"):
                        txt = res.get("text", "")
                        uncertain = res.get("uncertain_words") or []
                        toks = [t.to_dict() for t in OCR.tokenize_and_flag(txt, uncertain_layout_words=uncertain, confidence_threshold=thresh_val)]
                        return self._send_json({
                            "ok": True,
                            "engine": res["engine"],
                            "text": txt,
                            "raw_lines": res.get("raw_lines") or [],
                            "lines": res.get("lines") or [],
                            "uncertain_words": uncertain,
                            "diagnostics": res.get("diagnostics") or {},
                            "tokens": toks,
                            "summary": OCR.summarize(toks).to_dict(),
                            "note": res.get("note", ""),
                        })
                    ocr_warning = res.get("note", "Local OCR engine unavailable")
                except Exception as exc:
                    logger.exception("Local OCR failed during /api/ocr/extract")
                    return self._send_json({"ok": False, "error": f"OCR failed: {exc}"}, 500)
            else:
                ocr_warning = ""

            toks = [t.to_dict() for t in OCR.tokenize_and_flag(fallback, confidence_threshold=thresh_val)]
            lines = [{"index": i + 1, "text": ln, "word_count": len(ln.split()), "uncertain_words": []} for i, ln in enumerate(fallback.splitlines()) if ln.strip()]
            fallback_payload: Dict[str, Any] = {
                "ok": True,
                "engine": "shared-ocr-text",
                "text": fallback,
                "lines": lines,
                "raw_lines": [l["text"] for l in lines],
                "uncertain_words": [],
                "tokens": toks,
                "summary": OCR.summarize(toks).to_dict(),
                "diagnostics": {"total_words": len(fallback.split()), "total_lines": len(lines), "passes_run": 1, "words_realigned": 0, "rows_merged": 0, "skew_angle_deg": 0.0, "engine_variant": "text"},
            }
            if ocr_warning:
                fallback_payload["warning"] = ocr_warning
            return self._send_json(fallback_payload)

        if path == "/api/documents":
            title = str(body.get("title", "Untitled Document"))
            author = str(body.get("author", "Unknown"))
            text = str(body.get("text", "")).strip()
            if not text:
                return self._send_json({"error": "Document text cannot be empty"}, 400)
            res = DB.add_document(title, author, text, source_type=str(body.get("source_type", "text")), tokens=body.get("tokens"))
            return self._send_json({"created": res, "state": build_state(opts)}, 201)

        m_app_all = re.fullmatch(r"/api/documents/([^/]+)/approve-all", path)
        if m_app_all:
            doc = DB.approve_all_tokens(m_app_all.group(1))
            if not doc:
                return self._send_json({"error": "Document not found"}, 404)
            return self._send_json(build_state(opts))

        m_tok = re.fullmatch(r"/api/documents/([^/]+)/tokens/(\d+)", path)
        if m_tok:
            doc = DB.update_token(m_tok.group(1), int(m_tok.group(2)), str(body.get("action", "approve")), str(body.get("text", "")))
            if not doc:
                return self._send_json({"error": "Document or token not found"}, 404)
            return self._send_json(build_state(opts))

        if path == "/api/compare/pair":
            da = DB.get_document(str(body.get("doc_a_id", "")))
            db = DB.get_document(str(body.get("doc_b_id", "")))
            if not da or not db:
                return self._send_json({"error": "Documents not found"}, 404)
            corpus = [d["text"] for d in DB.list_documents()]
            pair = compare_pair(
                da,
                db,
                corpus,
                ngram_size=opts["ngram_size"],
                tfidf_weight=opts["tfidf_weight"],
                high_threshold=opts["high_threshold"],
                mod_threshold=opts["mod_threshold"],
                ignore_common=opts["ignore_common"],
            )
            pair["text_a"] = da["text"]
            pair["text_b"] = db["text"]
            return self._send_json(pair)

        if path == "/api/compare/mcq":
            key = body.get("answer_key", [])
            rows = body.get("students", [])
            return self._send_json({"pairs": detect_mcq_collusion(key, rows)})

        if path == "/api/decisions":
            DB.set_decision(str(body.get("pair_key", "")), str(body.get("status", "open")), str(body.get("note", "")))
            return self._send_json(build_state(opts))

        self._send_json({"error": "Endpoint not found"}, 404)


def main() -> None:
    url = f"http://{HOST}:{PORT}"
    srv = ThreadingHTTPServer((HOST, PORT), PlagHandler)
    logger.info("PlagGuard running at %s", url)
    logger.info("shared_ocr v%s (deskew + line verifier) | SQLite3 (plagiarism.db)", OCR.VERSION)

    timer: threading.Timer | None = None
    if os.environ.get("NO_BROWSER", "").lower() not in ("1", "true", "yes") and HOST in ("127.0.0.1", "localhost"):
        def _open_browser() -> None:
            try:
                webbrowser.open(url)
            except Exception as exc:
                logger.debug("Could not auto-open browser: %s", exc)

        timer = threading.Timer(0.4, _open_browser)
        timer.daemon = True
        timer.start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down PlagGuard.")
    finally:
        if timer:
            timer.cancel()
        srv.server_close()


if __name__ == "__main__":
    main()

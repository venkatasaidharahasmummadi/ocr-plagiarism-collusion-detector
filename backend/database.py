"""SQLite3 persistence layer for PlagGuard (Plagiarism Checker)."""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional

from shared_ocr import OcrPipeline

DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plagiarism.db")


class PlagiarismDB:
    def __init__(self, db_path: str = DB_PATH) -> None:
        self.db_path = db_path
        self.ocr = OcrPipeline()
        self.init_schema()
        if not self.list_documents():
            self.seed_demo_data()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self._conn() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS documents (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    author TEXT NOT NULL,
                    source_type TEXT NOT NULL DEFAULT 'text',
                    text TEXT NOT NULL,
                    tokens_json TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS decisions (
                    pair_key TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    note TEXT DEFAULT '',
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action TEXT NOT NULL,
                    details TEXT DEFAULT '',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                );
            """)

    def seed_demo_data(self) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM documents")
            conn.execute("DELETE FROM decisions")
            conn.execute("DELETE FROM audit_log")

            docs = [
                (
                    "DOC01", "DBMS Normalization Essay", "Ananya Reddy", "ocr_image",
                    "Database normalization is the process of organizing relational tables to minimize data redundancy and eliminate update, insertion, and deletion anomalies. First normal form enforces atomic values in every column. Second normal form removes partial functional dependencies on composite keys. Third normal form removes transitive dependencies between non-key attributes. Linking tables with a foreign key protects data integrity across queries.",
                ),
                (
                    "DOC02", "Normalization Lab Submission", "Rohit Sharma", "ocr_image",
                    "Database normaiization is the process of organizing relational tables to minimize data redundancy and eliminate update anomalies. First normal form enforces atomic values in every column. Second normal form removes partial functional dependencies on composite keys. Third normal form removes transitive dependencies between non-key attributes. Linking tables with a foreign key protects [unclear] integrity.",
                ),
                (
                    "DOC03", "Relational Schema Notes", "Vikram Rao", "ocr_image",
                    "Normalization splits relational tables to reduce duplicate rows and avoid update errors. In 1NF each cell contains a single indivisible value. In 2NF we eliminate partial dependency while 3NF removes transitive dependency. Using foreign keys preserves data integrity though extra joins affect query speed.",
                ),
                (
                    "DOC04", "ML Overfitting Assignment", "Priya Nair", "text",
                    "Overfitting happens when a machine learning model memorizes training data and noise instead of learning general patterns, causing low training error but poor accuracy on unseen test data. Common ways to reduce overfitting include L1 and L2 regularization, cross-validation, dropout in neural networks, pruning decision trees, and collecting more diverse training samples.",
                ),
                (
                    "DOC05", "Normalization Report (Copy)", "Arjun Mehta", "ocr_image",
                    "Database normalization is the process of organizing relational tables to minimize data redundancy and eliminate update, insertion, and deletion anomalies. First normal form enforces atomic values. Second normal form removes partial functional dependencies on composite keys. Linking tables with a foreign key keeps databa5e integrity strong.",
                ),
            ]
            for did, title, author, stype, txt in docs:
                toks = [t.to_dict() for t in self.ocr.tokenize_and_flag(txt)]
                conn.execute(
                    "INSERT INTO documents (id, title, author, source_type, text, tokens_json) VALUES (?, ?, ?, ?, ?, ?)",
                    (did, title, author, stype, txt, json.dumps(toks)),
                )
            conn.execute("INSERT INTO audit_log (action, details) VALUES (?, ?)", ("seed", "Initialized PlagGuard SQLite database with 5 sample documents"))

    def list_documents(self) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM documents ORDER BY id").fetchall()
            return [
                {
                    "id": r["id"],
                    "title": r["title"],
                    "author": r["author"],
                    "source_type": r["source_type"],
                    "text": r["text"],
                    "tokens": json.loads(r["tokens_json"]),
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def get_document(self, did: str) -> Optional[Dict[str, Any]]:
        for d in self.list_documents():
            if d["id"] == did:
                return d
        return None

    def add_document(self, title: str, author: str, text: str, source_type: str = "text", tokens: Optional[List[Dict]] = None) -> Dict[str, Any]:
        docs = self.list_documents()
        nums = [int(d["id"].replace("DOC", "")) for d in docs if d["id"].startswith("DOC") and d["id"][3:].isdigit()]
        new_id = f"DOC{(max(nums) + 1 if nums else 1):02d}"
        toks = tokens if tokens is not None else [t.to_dict() for t in self.ocr.tokenize_and_flag(text)]
        clean = self.ocr.tokens_to_text(toks)
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO documents (id, title, author, source_type, text, tokens_json) VALUES (?, ?, ?, ?, ?, ?)",
                (new_id, title.strip() or new_id, author.strip() or "Unknown", source_type, clean, json.dumps(toks)),
            )
            conn.execute("INSERT INTO audit_log (action, details) VALUES (?, ?)", ("doc_added", f"{new_id}: {title} ({author})"))
        return {"id": new_id}

    def update_document(self, did: str, title: str, author: str, text: str) -> Optional[Dict[str, Any]]:
        doc = self.get_document(did)
        if not doc:
            return None
        new_title = title.strip() or doc["title"]
        new_author = author.strip() or doc["author"]
        new_text = text.strip()
        toks = [t.to_dict() for t in self.ocr.tokenize_and_flag(new_text)]
        clean = self.ocr.tokens_to_text(toks)
        with self._conn() as conn:
            conn.execute(
                "UPDATE documents SET title=?, author=?, text=?, tokens_json=? WHERE id=?",
                (new_title, new_author, clean, json.dumps(toks), did),
            )
            conn.execute("INSERT INTO audit_log (action, details) VALUES (?, ?)", ("doc_edited", f"{did}: {new_title} ({new_author})"))
        return self.get_document(did)

    def approve_all_tokens(self, did: str) -> Optional[Dict[str, Any]]:
        doc = self.get_document(did)
        if not doc:
            return None
        tokens = doc["tokens"]
        changed = 0
        for tok in tokens:
            if tok.get("token_type") == "word" and tok.get("needs_approval") and tok.get("status") == "pending":
                tok["status"] = "approved"
                tok["needs_approval"] = False
                tok["flagged"] = False
                changed += 1
        rebuilt = self.ocr.tokens_to_text(tokens)
        with self._conn() as conn:
            conn.execute("UPDATE documents SET text=?, tokens_json=? WHERE id=?", (rebuilt, json.dumps(tokens), did))
            conn.execute("INSERT INTO audit_log (action, details) VALUES (?, ?)", ("ocr_bulk_approve", f"{did}: approved {changed} pending word(s)"))
        return self.get_document(did)

    def delete_document(self, did: str) -> bool:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM documents WHERE id=?", (did,))
            if cur.rowcount:
                conn.execute("INSERT INTO audit_log (action, details) VALUES (?, ?)", ("doc_deleted", did))
            return cur.rowcount > 0

    def update_token(self, did: str, token_index: int, action: str, new_text: str = "") -> Optional[Dict[str, Any]]:
        doc = self.get_document(did)
        if not doc:
            return None
        tokens = doc["tokens"]
        if token_index < 0 or token_index >= len(tokens):
            return None
        tok = tokens[token_index]
        if action == "approve":
            tok["text"] = new_text.strip() or tok["text"]
            tok["status"] = "approved"
            tok["needs_approval"] = False
            tok["flagged"] = False
        elif action == "keep":
            tok["status"] = "approved"
            tok["needs_approval"] = False
            tok["flagged"] = False
        elif action == "illegible":
            tok["status"] = "illegible"
            tok["needs_approval"] = False
            tok["flagged"] = False

        rebuilt = self.ocr.tokens_to_text(tokens)
        with self._conn() as conn:
            conn.execute("UPDATE documents SET text=?, tokens_json=? WHERE id=?", (rebuilt, json.dumps(tokens), did))
            conn.execute("INSERT INTO audit_log (action, details) VALUES (?, ?)", ("ocr_fix_" + action, f"{did}[{token_index}] -> {tok['text']}"))
        return self.get_document(did)

    def set_decision(self, pair_key: str, status: str, note: str = "") -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO decisions (pair_key, status, note, updated_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)",
                (pair_key, status, note),
            )
            conn.execute("INSERT INTO audit_log (action, details) VALUES (?, ?)", ("decision_" + status, f"{pair_key} {note}".strip()))

    def list_decisions(self) -> Dict[str, Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM decisions").fetchall()
            return {r["pair_key"]: dict(r) for r in rows}

    def list_audit_log(self, limit: int = 12) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT action, details, created_at FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

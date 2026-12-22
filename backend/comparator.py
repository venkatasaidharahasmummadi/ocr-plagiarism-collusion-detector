"""PlagGuard Comparison Engine v2.0 (Pure Python — zero mandatory pip installs!).

Combines 3 complementary plagiarism & collusion detection methods:
  1) TF-IDF + Cosine Similarity (catches paraphrased & vocabulary-overlap copying)
  2) Configurable N-Gram Shingle Jaccard Similarity (catches verbatim phrase copying)
  3) Shared Wrong-Answer MCQ Collusion Detector (catches identical rare mistakes)
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Dict, List, Set, Tuple

STOP_WORDS: Set[str] = {
    "the", "a", "an", "is", "are", "was", "were", "to", "of", "in", "for", "on", "with",
    "as", "by", "at", "and", "or", "that", "this", "it", "be", "from", "can", "into",
    "when", "which", "also", "very", "its", "their", "they", "we", "has", "have", "had",
}


def _stem(word: str) -> str:
    w = re.sub(r"[^a-z0-9]", "", word.lower())
    for suf, rep in (
        ("ization", "iz"), ("isation", "iz"), ("ation", ""), ("ition", ""),
        ("ement", ""), ("ment", ""), ("ness", ""), ("ties", "ty"),
        ("tion", ""), ("sion", ""), ("ing", ""), ("ies", "y"), ("ed", ""), ("es", ""), ("s", ""),
    ):
        if len(w) > len(suf) + 2 and w.endswith(suf):
            return w[: -len(suf)] + rep
    return w


def _clean_words(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", str(text or "").lower())


def _stemmed_tokens(text: str, ignore_common: bool = True) -> List[str]:
    return [
        _stem(w)
        for w in _clean_words(text)
        if len(w) > 2 and (not ignore_common or w not in STOP_WORDS)
    ]


def shingles(text: str, n: int = 3) -> Set[str]:
    n = max(1, min(8, int(n)))
    words = _clean_words(text)
    if len(words) < n:
        return set(words)
    return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}


def jaccard_ngrams(text_a: str, text_b: str, n: int = 3) -> Tuple[float, List[str]]:
    a, b = shingles(text_a, n), shingles(text_b, n)
    if not a or not b:
        return 0.0, []
    shared = sorted(a & b)
    return len(shared) / len(a | b), shared


def tfidf_cosine(
    text_a: str,
    text_b: str,
    corpus: List[str] | None = None,
    ignore_common: bool = True,
) -> float:
    docs = [_stemmed_tokens(text_a, ignore_common), _stemmed_tokens(text_b, ignore_common)]
    if corpus:
        docs.extend(_stemmed_tokens(c, ignore_common) for c in corpus)
    if not docs[0] or not docs[1]:
        return 0.0

    vocab = sorted({t for d in docs for t in d})
    n_docs = len(docs)
    idf: Dict[str, float] = {
        term: math.log((1 + n_docs) / (1 + sum(1 for d in docs if term in d))) + 1.0
        for term in vocab
    }

    def _vec(toks: List[str]) -> Dict[str, float]:
        counts = Counter(toks)
        total = max(1, len(toks))
        return {t: (c / total) * idf[t] for t, c in counts.items()}

    va, vb = _vec(docs[0]), _vec(docs[1])
    dot = sum(va.get(k, 0.0) * vb.get(k, 0.0) for k in set(va) | set(vb))
    ma = math.sqrt(sum(v * v for v in va.values()))
    mb = math.sqrt(sum(v * v for v in vb.values()))
    return (dot / (ma * mb)) if (ma and mb) else 0.0


def _split_sentences(text: str) -> List[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", str(text or "")) if len(s.strip()) >= 12]


def find_matching_sentences(
    text_a: str,
    text_b: str,
    threshold: float = 0.42,
    ngram_size: int = 3,
    ignore_common: bool = True,
) -> List[Dict[str, Any]]:
    """Pair sentences with high semantic or exact n-gram similarity for side-by-side review."""
    sa, sb = _split_sentences(text_a), _split_sentences(text_b)
    matches: List[Dict[str, Any]] = []
    for a in sa:
        best_b, best_sim = "", 0.0
        for b in sb:
            c_sim = tfidf_cosine(a, b, ignore_common=ignore_common)
            j_sim, _ = jaccard_ngrams(a, b, ngram_size)
            score = max(c_sim, j_sim * 1.15)
            if score > best_sim:
                best_sim = score
                best_b = b
        if best_b and best_sim >= threshold:
            matches.append({
                "sentence_a": a,
                "sentence_b": best_b,
                "similarity_pct": round(min(100.0, best_sim * 100), 1),
            })
    return sorted(matches, key=lambda x: x["similarity_pct"], reverse=True)


def compare_pair(
    doc_a: Dict[str, Any],
    doc_b: Dict[str, Any],
    corpus: List[str] | None = None,
    ngram_size: int = 3,
    tfidf_weight: float = 0.55,
    high_threshold: float = 50.0,
    mod_threshold: float = 25.0,
    ignore_common: bool = True,
) -> Dict[str, Any]:
    """Full forensic comparison of two documents with configurable weights & thresholds."""
    ta, tb = doc_a.get("text", ""), doc_b.get("text", "")
    n = max(2, min(5, int(ngram_size)))
    w_tf = max(0.0, min(1.0, float(tfidf_weight)))
    w_jac = 1.0 - w_tf

    cos = tfidf_cosine(ta, tb, corpus, ignore_common=ignore_common)
    jac, shared_phrases = jaccard_ngrams(ta, tb, n)
    combined = min(1.0, cos * w_tf + jac * w_jac)
    combined_pct = round(combined * 100, 1)
    jac_pct = round(jac * 100, 1)

    if combined_pct >= float(high_threshold) or jac_pct >= max(35.0, float(high_threshold) - 10.0):
        risk = "high"
    elif combined_pct >= float(mod_threshold) or jac_pct >= max(14.0, float(mod_threshold) - 7.0):
        risk = "moderate"
    else:
        risk = "low"

    # Build highlight words from shared phrases & shared meaningful stemmed words
    hl_words = sorted({
        w for ph in shared_phrases for w in ph.split()
        if len(w) >= 3 and (not ignore_common or w not in STOP_WORDS)
    })
    wa_set = {w for w in _clean_words(ta) if len(w) >= 4 and (not ignore_common or w not in STOP_WORDS)}
    wb_set = {w for w in _clean_words(tb) if len(w) >= 4 and (not ignore_common or w not in STOP_WORDS)}
    shared_words = sorted(wa_set & wb_set)

    return {
        "pair_key": "__".join(sorted([doc_a["id"], doc_b["id"]])),
        "doc_a": {"id": doc_a["id"], "title": doc_a["title"], "author": doc_a["author"]},
        "doc_b": {"id": doc_b["id"], "title": doc_b["title"], "author": doc_b["author"]},
        "tfidf_pct": round(cos * 100, 1),
        "jaccard_pct": jac_pct,
        "combined_pct": combined_pct,
        "ngram_size": n,
        "tfidf_weight": round(w_tf, 2),
        "risk": risk,
        "shared_phrases": shared_phrases[:60],
        "highlight_words": hl_words[:70],
        "shared_words": shared_words[:80],
        "matching_sentences": find_matching_sentences(ta, tb, ngram_size=n, ignore_common=ignore_common),
        "word_count_a": len(_clean_words(ta)),
        "word_count_b": len(_clean_words(tb)),
    }


def detect_mcq_collusion(answer_key: List[str], student_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Detect pairs of students who picked the exact same WRONG MCQ options."""
    key = [k.strip().upper() for k in answer_key if k.strip()]
    results: List[Dict[str, Any]] = []
    for i in range(len(student_rows)):
        for j in range(i + 1, len(student_rows)):
            sa, sb = student_rows[i], student_rows[j]
            aa = [x.strip().upper() for x in sa["answers"]]
            ab = [x.strip().upper() for x in sb["answers"]]
            shared_wrong = []
            both_correct = 0
            for qi, correct in enumerate(key):
                va = aa[qi] if qi < len(aa) else ""
                vb = ab[qi] if qi < len(ab) else ""
                if va == correct and vb == correct:
                    both_correct += 1
                elif va and vb and va != correct and va == vb:
                    shared_wrong.append({"q": qi + 1, "picked": va, "correct": correct})

            wa = sum(1 for qi, c in enumerate(key) if qi < len(aa) and aa[qi] and aa[qi] != c)
            wb = sum(1 for qi, c in enumerate(key) if qi < len(ab) and ab[qi] and ab[qi] != c)
            overlap = (len(shared_wrong) / max(1, min(wa, wb))) if min(wa, wb) > 0 else 0.0
            risk = "high" if len(shared_wrong) >= 3 or (len(shared_wrong) >= 2 and overlap >= 0.7) else ("moderate" if len(shared_wrong) >= 2 else "low")
            results.append({
                "student_a": sa["name"],
                "student_b": sb["name"],
                "shared_wrong_count": len(shared_wrong),
                "shared_wrong": shared_wrong,
                "both_correct": both_correct,
                "wrong_overlap_pct": round(overlap * 100, 1),
                "risk": risk,
            })
    return sorted(results, key=lambda r: (r["shared_wrong_count"], r["wrong_overlap_pct"]), reverse=True)

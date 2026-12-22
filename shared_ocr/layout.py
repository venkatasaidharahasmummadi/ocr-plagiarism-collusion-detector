"""Multi-Pass Geometric OCR Layout Reconstructor & Misplaced-Word Verifier.

Fixes the common OCR defect where words on slightly tilted, curved, or
tightly-spaced pages end up placed on the line ABOVE or BELOW the words
they actually belong next to.

Pure Python (zero external dependencies).
"""
from __future__ import annotations

import math
import re
import statistics
from typing import Any, Dict, List, Optional, Tuple


_PUNCT_RE = re.compile(r"^[\.,:;!?\-–—=+*/\\|^~'\"`()\[\]{}<>_]+$")


def _is_tiny_or_punct(w: Dict[str, Any], median_h: float) -> bool:
    txt = str(w.get("text", "")).strip()
    if not txt:
        return True
    if _PUNCT_RE.match(txt):
        return True
    if float(w.get("h", 0)) < max(4.0, median_h * 0.42):
        return True
    return False


def _estimate_skew_angle(words: List[Dict[str, Any]], winrt_angle: Optional[float]) -> float:
    """Estimate page tilt in degrees using WinRT TextAngle + consecutive word-pair slopes."""
    slopes: List[float] = []
    by_line: Dict[int, List[Dict[str, Any]]] = {}
    for w in words:
        lid = int(w.get("line_id", -1))
        if lid >= 0:
            by_line.setdefault(lid, []).append(w)

    for grp in by_line.values():
        if len(grp) < 2:
            continue
        grp_sorted = sorted(grp, key=lambda x: float(x["x"]))
        for i in range(len(grp_sorted) - 1):
            a, b = grp_sorted[i], grp_sorted[i + 1]
            # Only trust pairs of similar height with reasonable horizontal span
            ha, hb = float(a["h"]), float(b["h"])
            if ha <= 0 or hb <= 0:
                continue
            if min(ha, hb) / max(ha, hb) < 0.5:
                continue
            cxa = float(a["x"]) + float(a["w"]) / 2.0
            cxb = float(b["x"]) + float(b["w"]) / 2.0
            dx = cxb - cxa
            if dx < max(12.0, min(ha, hb) * 0.6):
                continue
            cya = float(a["y"]) + ha / 2.0
            cyb = float(b["y"]) + hb / 2.0
            ang = math.degrees(math.atan2(cyb - cya, dx))
            if abs(ang) <= 25.0:
                slopes.append(ang)

    pair_angle: Optional[float] = statistics.median(slopes) if len(slopes) >= 4 else None
    valid_winrt: Optional[float] = None
    if winrt_angle is not None:
        try:
            va = float(winrt_angle)
            if abs(va) <= 25.0 and not math.isnan(va):
                valid_winrt = va
        except (TypeError, ValueError):
            valid_winrt = None

    if valid_winrt is not None and pair_angle is not None:
        # When both agree within 2°, blend them; otherwise trust robust median pair slope
        if abs(valid_winrt - pair_angle) <= 2.0:
            return (valid_winrt + pair_angle) / 2.0
        return pair_angle if len(slopes) >= 6 else valid_winrt
    if pair_angle is not None:
        return pair_angle
    if valid_winrt is not None:
        return valid_winrt
    return 0.0


def _prepare_words(
    raw_words: List[Dict[str, Any]],
    skew_deg: float,
    img_w: float,
    img_h: float,
) -> List[Dict[str, Any]]:
    """De-rotate word bounding box centers back to horizontal coordinates."""
    cx0 = img_w / 2.0 if img_w > 0 else 0.0
    cy0 = img_h / 2.0 if img_h > 0 else 0.0
    rad = math.radians(-skew_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)

    out: List[Dict[str, Any]] = []
    for i, rw in enumerate(raw_words):
        txt = str(rw.get("text", "")).strip()
        if not txt:
            continue
        x = float(rw.get("x", 0.0))
        y = float(rw.get("y", 0.0))
        w = max(1.0, float(rw.get("w", 1.0)))
        h = max(1.0, float(rw.get("h", 1.0)))
        cx = x + w / 2.0
        cy = y + h / 2.0
        dx, dy = cx - cx0, cy - cy0
        rx = cx0 + (dx * cos_a - dy * sin_a)
        ry = cy0 + (dx * sin_a + dy * cos_a)
        r_left = rx - w / 2.0
        r_right = rx + w / 2.0
        out.append({
            "id": i,
            "text": txt,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "line_id": int(rw.get("line_id", -1)),
            "word_id": int(rw.get("word_id", i)),
            "rx": rx,
            "ry": ry,
            "r_left": r_left,
            "r_right": r_right,
            "r_top": ry - h / 2.0,
            "r_bot": ry + h / 2.0,
            # Bottom baseline approximates writing rule better for mixed ascenders/lowercase
            "r_base": ry + h * 0.36,
            "layout_uncertain": False,
            "layout_note": "",
        })
    return out


def _median_height(words: List[Dict[str, Any]]) -> float:
    body_h = [
        w["h"] for w in words
        if w["h"] >= 6.0 and not _PUNCT_RE.match(w["text"])
    ]
    if body_h:
        return max(8.0, float(statistics.median(body_h)))
    all_h = [w["h"] for w in words if w["h"] > 0]
    return max(8.0, float(statistics.median(all_h))) if all_h else 16.0


def _local_row_y(row: List[Dict[str, Any]], target_x: float, exclude_id: int = -1) -> Tuple[float, float, float]:
    """Predict a row's vertical center (ry), height, and bottom baseline near target_x.

    Uses nearest horizontal neighbor(s) blended with row median so tilted or curved
    camera photos don't pull words into the line above or below.
    """
    candidates = [w for w in row if w["id"] != exclude_id]
    if not candidates:
        return 0.0, 16.0, 0.0
    med_y = float(statistics.median(w["ry"] for w in candidates))
    med_h = float(statistics.median(w["h"] for w in candidates))
    med_base = float(statistics.median(w["r_base"] for w in candidates))

    # Nearest 2 words horizontally
    by_dist = sorted(candidates, key=lambda w: min(abs(w["r_left"] - target_x), abs(w["r_right"] - target_x), abs(w["rx"] - target_x)))
    nearest = by_dist[:2]
    weights = [1.0 / (1.0 + abs(w["rx"] - target_x) / 120.0) for w in nearest]
    wsum = sum(weights) or 1.0
    nn_y = sum(w["ry"] * wt for w, wt in zip(nearest, weights)) / wsum
    nn_h = sum(w["h"] * wt for w, wt in zip(nearest, weights)) / wsum
    nn_base = sum(w["r_base"] * wt for w, wt in zip(nearest, weights)) / wsum

    # 75% nearest neighbor, 25% row median (resists both curve & single-word outlier!)
    return (0.75 * nn_y + 0.25 * med_y), (0.70 * nn_h + 0.30 * med_h), (0.75 * nn_base + 0.25 * med_base)


def _vert_overlap_ratio(w: Dict[str, Any], pred_y: float, pred_h: float) -> float:
    r_top = pred_y - pred_h / 2.0
    r_bot = pred_y + pred_h / 2.0
    ov = max(0.0, min(w["r_bot"], r_bot) - max(w["r_top"], r_top))
    return ov / max(1.0, min(w["h"], pred_h))


def _horiz_collision_penalty(w: Dict[str, Any], row: List[Dict[str, Any]], median_h: float) -> float:
    """Penalize stacking a word directly on top of another word's center X range.

    Uses a permissive threshold (>68%) so slightly overlapping cursive/italic
    side-by-side words stay on the SAME line instead of splitting into an orphan line!
    """
    for other in row:
        if other["id"] == w["id"]:
            continue
        ov = max(0.0, min(w["r_right"], other["r_right"]) - max(w["r_left"], other["r_left"]))
        min_w = max(1.0, min(w["w"], other["w"]))
        if ov / min_w > 0.68:
            return median_h * 0.55
    return 0.0


def _score_word_for_row(
    w: Dict[str, Any],
    row: List[Dict[str, Any]],
    median_h: float,
) -> float:
    """Lower score = better vertical fit for placing word `w` inside `row`."""
    candidates = [x for x in row if x["id"] != w["id"]]
    if not candidates:
        return 1e9
    pred_y, pred_h, pred_base = _local_row_y(candidates, w["rx"])
    dy = abs(w["ry"] - pred_y)
    db = abs(w["r_base"] - pred_base)
    ov = _vert_overlap_ratio(w, pred_y, pred_h)
    # Combined vertical error (favor center for punctuation, blend baseline+center for body words)
    is_punct = bool(_PUNCT_RE.match(w["text"]))
    err = dy if is_punct else (0.62 * dy + 0.38 * db)

    # Slight reward for vertical overlap
    if ov > 0.25:
        err -= min(0.18 * median_h, ov * 0.14 * median_h)

    # Tie-breaker bonus when original WinRT line_id matches multiple words already in this row
    same_lid = sum(1 for x in candidates if x["line_id"] == w["line_id"] and w["line_id"] >= 0)
    if same_lid >= 1:
        err -= min(0.14 * median_h, 0.08 * median_h + 0.02 * median_h * same_lid)

    # Strong guard against stacking two words on the exact same X coordinate
    err += _horiz_collision_penalty(w, candidates, median_h)
    return max(0.0, err)


def _rows_horiz_overlap_fraction(row_a: List[Dict[str, Any]], row_b: List[Dict[str, Any]]) -> float:
    smaller, larger = (row_a, row_b) if len(row_a) <= len(row_b) else (row_b, row_a)
    if not smaller:
        return 0.0
    hits = 0
    for wa in smaller:
        for wb in larger:
            ov = max(0.0, min(wa["r_right"], wb["r_right"]) - max(wa["r_left"], wb["r_left"]))
            if ov / max(1.0, min(wa["w"], wb["w"])) > 0.45:
                hits += 1
                break
    return hits / len(smaller)


def _row_median_y(row: List[Dict[str, Any]]) -> float:
    return float(statistics.median(w["ry"] for w in row)) if row else 0.0


def _format_row_text(row: List[Dict[str, Any]], median_h: float, preserve_wide_gaps: bool = False) -> str:
    ordered = sorted(row, key=lambda w: w["r_left"])
    if not ordered:
        return ""
    parts: List[str] = [ordered[0]["text"]]
    for prev, cur in zip(ordered, ordered[1:]):
        gap = cur["r_left"] - prev["r_right"]
        # Smart punctuation attachment (no space before . , : ; ! ? % ) ] })
        if cur["text"] in (".", ",", ":", ";", "!", "?", "%", ")", "]", "}"):
            parts.append(cur["text"])
        elif prev["text"] in ("(", "[", "{", "$", "₹"):
            parts.append(cur["text"])
        elif preserve_wide_gaps and gap > median_h * 3.8:
            parts.append("    " + cur["text"])
        else:
            parts.append(" " + cur["text"])
    return "".join(parts)


def _detect_two_column_split(rows: List[List[Dict[str, Any]]], img_w: float, median_h: float) -> Optional[float]:
    """Return X coordinate of vertical gutter if page is cleanly 2-column, else None."""
    if len(rows) < 4 or img_w <= 100:
        return None
    # Test candidate gutter positions in middle 32%..68% of page width
    lo = img_w * 0.32
    hi = img_w * 0.68
    best_x: Optional[float] = None
    best_score = -1.0
    steps = 36
    min_gutter = max(18.0, median_h * 2.0)

    for s in range(steps + 1):
        gx = lo + (hi - lo) * (s / steps)
        clean_rows = 0
        both_sides = 0
        for row in rows:
            crosses = any((w["r_left"] < gx + min_gutter * 0.35 and w["r_right"] > gx - min_gutter * 0.35) for w in row)
            if not crosses:
                clean_rows += 1
                has_left = any(w["r_right"] <= gx for w in row)
                has_right = any(w["r_left"] >= gx for w in row)
                if has_left and has_right:
                    both_sides += 1
        frac_clean = clean_rows / len(rows)
        if frac_clean >= 0.85 and both_sides >= max(3, int(len(rows) * 0.45)):
            score = frac_clean * 10 + both_sides
            if score > best_score:
                best_score = score
                best_x = gx
    return best_x


def _cluster_and_verify(
    words: List[Dict[str, Any]],
    median_h: float,
    max_passes: int = 4,
) -> Tuple[List[List[Dict[str, Any]]], Dict[str, Any]]:
    body = [w for w in words if not _is_tiny_or_punct(w, median_h)]
    tiny = [w for w in words if _is_tiny_or_punct(w, median_h)]

    # Pass 1: anchor rows using body words first (so tiny punctuation can't pull lines off!)
    rows: List[List[Dict[str, Any]]] = []
    for w in sorted(body, key=lambda x: (x["ry"], x["rx"])):
        best_idx = -1
        best_err = 1e9
        for i, row in enumerate(rows):
            pred_y, pred_h, _ = _local_row_y(row, w["rx"])
            dy = abs(w["ry"] - pred_y)
            ov = _vert_overlap_ratio(w, pred_y, pred_h)
            if (dy <= 0.48 * median_h or (ov >= 0.38 and dy <= 0.65 * median_h)):
                err = _score_word_for_row(w, row, median_h)
                if err < best_err and err <= 0.85 * median_h:
                    best_err = err
                    best_idx = i
        if best_idx >= 0:
            rows[best_idx].append(w)
        else:
            rows.append([w])

    # Attach tiny/punctuation words to closest vertical + horizontal anchor row
    for w in sorted(tiny, key=lambda x: (x["ry"], x["rx"])):
        best_idx = -1
        best_score = 1e9
        for i, row in enumerate(rows):
            # Nearest horizontal word inside this row
            nearest = min(
                row,
                key=lambda x: min(abs(x["r_left"] - w["r_right"]), abs(w["r_left"] - x["r_right"]), abs(x["rx"] - w["rx"])),
            )
            dy = abs(w["ry"] - nearest["ry"])
            db = abs(w["r_bot"] - nearest["r_bot"])
            # Allow periods/commas slightly below center near baseline
            vdist = min(dy, db) if w["text"] in (".", ",", "_", ";", ":") else dy
            if vdist > median_h * 0.92:
                continue
            hgap = max(0.0, max(nearest["r_left"] - w["r_right"], w["r_left"] - nearest["r_right"]))
            same_lid_bonus = -median_h * 0.16 if (w["line_id"] >= 0 and nearest["line_id"] == w["line_id"]) else 0.0
            score = vdist + hgap * 0.08 + same_lid_bonus
            if score < best_score:
                best_score = score
                best_idx = i
        if best_idx >= 0:
            rows[best_idx].append(w)
        else:
            rows.append([w])

    # Iterative multi-pass verification: check for split rows & words misplaced above/below!
    passes_run = 0
    words_realigned = 0
    rows_merged = 0
    realignment_log: List[Dict[str, Any]] = []
    max_p = max(1, min(6, int(max_passes)))

    for p in range(max_p):
        passes_run += 1
        changed = False
        rows = [r for r in rows if r]
        rows.sort(key=_row_median_y)

        # (a) Merge accidentally split horizontal rows
        i = 0
        while i < len(rows) - 1:
            ra, rb = rows[i], rows[i + 1]
            vdiff = abs(_row_median_y(ra) - _row_median_y(rb))
            hov = _rows_horiz_overlap_fraction(ra, rb)
            # Check edge-neighbor alignment (handles slightly curved or sloped split lines)
            edge_close = False
            if ra and rb:
                left_a = min(ra, key=lambda x: x["rx"])
                right_a = max(ra, key=lambda x: x["rx"])
                left_b = min(rb, key=lambda x: x["rx"])
                right_b = max(rb, key=lambda x: x["rx"])
                edge_min = min(abs(right_a["ry"] - left_b["ry"]), abs(right_b["ry"] - left_a["ry"]))
                if edge_min <= 0.45 * median_h and hov < 0.2:
                    edge_close = True
            # Check vertical alignment of single-word orphan row directly against neighbors
            orphan_merge = False
            if len(ra) == 1 or len(rb) == 1:
                solo, group = (ra[0], rb) if len(ra) == 1 else (rb[0], ra)
                py, _, _ = _local_row_y(group, solo["rx"])
                if abs(solo["ry"] - py) <= 0.42 * median_h:
                    orphan_merge = True
            if (vdiff <= 0.50 * median_h and hov < 0.25) or edge_close or orphan_merge:
                rows[i] = sorted(ra + rb, key=lambda x: x["r_left"])
                rows.pop(i + 1)
                rows_merged += 1
                changed = True
                continue
            i += 1

        # (b) Check every word against its current row vs row above vs row below
        moves: List[Tuple[int, int, Dict[str, Any], float, float]] = []
        for r_idx, row in enumerate(rows):
            if len(row) <= 1 and len(rows) <= 1:
                continue
            for w in list(row):
                # Distance to current row (only valid if row has at least 1 other word)
                has_peer = len(row) > 1
                cur_err = _score_word_for_row(w, row, median_h) if has_peer else median_h * 0.65
                best_idx = r_idx
                best_err = cur_err
                for cand in (r_idx - 1, r_idx + 1):
                    if cand < 0 or cand >= len(rows):
                        continue
                    c_err = _score_word_for_row(w, rows[cand], median_h)
                    # Require meaningful improvement so borderline words don't oscillate
                    if c_err < best_err * 0.78 and (cur_err - c_err) >= max(1.8, 0.12 * median_h):
                        # Extra guard: don't let a word jump more than ~1.1*median_h vertically
                        py, _, _ = _local_row_y(rows[cand], w["rx"])
                        if abs(w["ry"] - py) <= median_h * 1.15:
                            best_err = c_err
                            best_idx = cand
                if best_idx != r_idx:
                    moves.append((r_idx, best_idx, w, cur_err, best_err))

        if moves:
            changed = True
            for src_i, dst_i, w, old_e, new_e in moves:
                if w in rows[src_i]:
                    rows[src_i].remove(w)
                    rows[dst_i].append(w)
                    words_realigned += 1
                    if len(realignment_log) < 25:
                        realignment_log.append({
                            "word": w["text"],
                            "from_line": src_i + 1,
                            "to_line": dst_i + 1,
                            "direction": "up" if dst_i < src_i else "down",
                            "improvement_px": round(old_e - new_e, 1),
                        })

        rows = [sorted(r, key=lambda x: x["r_left"]) for r in rows if r]
        rows.sort(key=_row_median_y)

        # Always run at least 2 passes when max_p >= 2 to confirm stability
        if not changed and p >= 1:
            break

    # Final pass: mark any still-ambiguous words right near the midpoint between two lines
    layout_warnings = 0
    for r_idx, row in enumerate(rows):
        if len(row) < 2:
            continue
        for w in row:
            cur_err = _score_word_for_row(w, row, median_h)
            if cur_err < median_h * 0.28:
                continue
            for cand in (r_idx - 1, r_idx + 1):
                if 0 <= cand < len(rows):
                    c_err = _score_word_for_row(w, rows[cand], median_h)
                    if abs(c_err - cur_err) <= median_h * 0.16 and c_err <= median_h * 0.65:
                        w["layout_uncertain"] = True
                        w["layout_note"] = f"Close to line {'above' if cand < r_idx else 'below'} (line {cand + 1}) — verify placement"
                        layout_warnings += 1
                        break

    stats = {
        "passes_run": passes_run,
        "words_realigned": words_realigned,
        "rows_merged": rows_merged,
        "layout_warnings": layout_warnings,
        "realignment_log": realignment_log,
    }
    return rows, stats


def reconstruct_lines(
    raw_words: List[Dict[str, Any]],
    raw_lines: Optional[List[str]] = None,
    text_angle: Optional[float] = None,
    img_width: float = 0.0,
    img_height: float = 0.0,
    mode: str = "auto",
    max_passes: int = 4,
    engine_variant: str = "upscaled",
) -> Dict[str, Any]:
    """Reconstruct accurately ordered lines from OCR bounding boxes."""
    if not raw_words:
        fallback_txt = "\n".join(raw_lines or []).strip()
        return {
            "text": fallback_txt,
            "lines": [
                {"index": i + 1, "text": ln, "word_count": len(ln.split()), "uncertain_words": []}
                for i, ln in enumerate(fallback_txt.splitlines())
                if ln.strip()
            ],
            "uncertain_words": [],
            "diagnostics": {
                "skew_angle_deg": 0.0,
                "passes_run": 0,
                "words_realigned": 0,
                "rows_merged": 0,
                "layout_warnings": 0,
                "realignment_log": [],
                "engine_variant": engine_variant,
                "column_mode": mode,
                "columns_detected": 1,
                "total_words": len(fallback_txt.split()),
                "total_lines": len([l for l in fallback_txt.splitlines() if l.strip()]),
            },
        }

    # Mode: raw WinRT lines (for direct side-by-side comparison)
    if mode == "winrt_lines" and raw_lines:
        clean_lines = [str(l).strip() for l in raw_lines if str(l).strip()]
        return {
            "text": "\n".join(clean_lines),
            "lines": [
                {"index": i + 1, "text": ln, "word_count": len(ln.split()), "uncertain_words": []}
                for i, ln in enumerate(clean_lines)
            ],
            "uncertain_words": [],
            "diagnostics": {
                "skew_angle_deg": round(float(text_angle or 0.0), 2),
                "passes_run": 1,
                "words_realigned": 0,
                "rows_merged": 0,
                "layout_warnings": 0,
                "realignment_log": [],
                "engine_variant": engine_variant,
                "column_mode": "winrt_lines",
                "columns_detected": 1,
                "total_words": len(raw_words),
                "total_lines": len(clean_lines),
            },
        }

    skew_deg = _estimate_skew_angle(raw_words, text_angle)
    words = _prepare_words(raw_words, skew_deg, img_width, img_height)
    median_h = _median_height(words)
    rows, stats = _cluster_and_verify(words, median_h, max_passes=max_passes)

    columns_detected = 1
    ordered_rows: List[List[Dict[str, Any]]] = rows
    preserve_gaps = False

    if mode in ("auto", "preserve_columns"):
        gutter_x = _detect_two_column_split(rows, img_width, median_h)
        if gutter_x is not None and mode == "preserve_columns":
            columns_detected = 2
            left_rows: List[List[Dict[str, Any]]] = []
            right_rows: List[List[Dict[str, Any]]] = []
            for r in rows:
                l_part = [w for w in r if w["rx"] < gutter_x]
                r_part = [w for w in r if w["rx"] >= gutter_x]
                if l_part:
                    left_rows.append(sorted(l_part, key=lambda x: x["r_left"]))
                if r_part:
                    right_rows.append(sorted(r_part, key=lambda x: x["r_left"]))
            ordered_rows = left_rows + right_rows
        elif mode == "auto" and gutter_x is not None:
            preserve_gaps = True
            columns_detected = 2

    structured_lines: List[Dict[str, Any]] = []
    uncertain_map: List[Dict[str, str]] = []
    text_lines: List[str] = []

    for idx, row in enumerate(ordered_rows):
        line_txt = _format_row_text(row, median_h, preserve_wide_gaps=preserve_gaps)
        if not line_txt:
            continue
        u_words = [
            {"word": w["text"], "line": idx + 1, "note": w["layout_note"]}
            for w in row
            if w.get("layout_uncertain")
        ]
        uncertain_map.extend(u_words)
        text_lines.append(line_txt)
        structured_lines.append({
            "index": idx + 1,
            "text": line_txt,
            "word_count": len(row),
            "y_avg": round(_row_median_y(row), 1),
            "uncertain_words": [u["word"] for u in u_words],
        })

    return {
        "text": "\n".join(text_lines),
        "lines": structured_lines,
        "uncertain_words": uncertain_map,
        "diagnostics": {
            "skew_angle_deg": round(skew_deg, 2),
            "passes_run": stats["passes_run"],
            "words_realigned": stats["words_realigned"],
            "rows_merged": stats["rows_merged"],
            "layout_warnings": stats["layout_warnings"],
            "realignment_log": stats["realignment_log"],
            "engine_variant": engine_variant,
            "column_mode": mode,
            "columns_detected": columns_detected,
            "total_words": len(words),
            "total_lines": len(structured_lines),
        },
    }

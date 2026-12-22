"""Unit tests for shared_ocr v2.0 multi-pass deskew & line-order verifier."""
import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from shared_ocr import OcrPipeline, reconstruct_lines


def _make_tilted_line_words(line_text, base_y, angle_deg, line_id, x_start=100, step_x=115, h=24, img_w=1200, img_h=800):
    rad = math.radians(angle_deg)
    cx0, cy0 = img_w / 2.0, img_h / 2.0
    words = []
    for wi, txt in enumerate(line_text.split()):
        wx = x_start + wi * step_x
        wy = base_y
        dx, dy = (wx + 40) - cx0, (wy + h / 2.0) - cy0
        rx = cx0 + dx * math.cos(rad) - dy * math.sin(rad) - 40
        ry = cy0 + dx * math.sin(rad) + dy * math.cos(rad) - h / 2.0
        wh = 6 if txt in (".", ",") else h
        wy_adj = ry + (h - wh) if txt in (".", ",") else ry
        words.append({
            "text": txt,
            "x": round(rx, 1),
            "y": round(wy_adj, 1),
            "w": max(10, len(txt) * 14),
            "h": wh,
            "line_id": line_id,
            "word_id": wi,
        })
    return words


class TestLayoutVerifier(unittest.TestCase):
    def test_tilted_page_keeps_words_on_true_line(self):
        # At 5.5 degrees tilt across 900px, the right side of Line 1 drops BELOW the left side of Line 2!
        w1 = _make_tilted_line_words("Database normalization reduces duplicate rows easily", 120, 5.5, 0)
        w2 = _make_tilted_line_words("Second normal form removes partial dependencies", 170, 5.5, 1)
        w3 = _make_tilted_line_words("Third normal form eliminates transitive errors", 220, 5.5, 2)
        all_words = w1 + w2 + w3

        res = reconstruct_lines(all_words, text_angle=5.5, img_width=1200, img_height=800, mode="auto", max_passes=4)
        lines = res["text"].splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], "Database normalization reduces duplicate rows easily")
        self.assertEqual(lines[1], "Second normal form removes partial dependencies")
        self.assertEqual(lines[2], "Third normal form eliminates transitive errors")
        self.assertGreaterEqual(res["diagnostics"]["passes_run"], 2)

    def test_tiny_punctuation_stays_attached_to_line(self):
        words = [
            {"text": "Hello", "x": 40, "y": 100, "w": 80, "h": 26, "line_id": 0, "word_id": 0},
            {"text": "world", "x": 135, "y": 100, "w": 80, "h": 26, "line_id": 0, "word_id": 1},
            {"text": ".", "x": 218, "y": 120, "w": 7, "h": 6, "line_id": 0, "word_id": 2},
            {"text": "Next", "x": 40, "y": 152, "w": 70, "h": 26, "line_id": 1, "word_id": 0},
            {"text": "line", "x": 125, "y": 152, "w": 60, "h": 26, "line_id": 1, "word_id": 1},
            {"text": "here", "x": 195, "y": 152, "w": 65, "h": 26, "line_id": 1, "word_id": 2},
            {"text": ".", "x": 263, "y": 172, "w": 7, "h": 6, "line_id": 1, "word_id": 3},
        ]
        res = reconstruct_lines(words, img_width=600, img_height=400, max_passes=4)
        self.assertEqual(res["text"].splitlines(), ["Hello world.", "Next line here."])

    def test_misplaced_word_on_wrong_line_is_verified_without_breaking(self):
        # Word "key" sits vertically right with line 2 even though tagged line_id=0
        words = [
            {"text": "First", "x": 40, "y": 100, "w": 70, "h": 24, "line_id": 0, "word_id": 0},
            {"text": "sentence", "x": 125, "y": 100, "w": 110, "h": 24, "line_id": 0, "word_id": 1},
            {"text": "Second", "x": 40, "y": 160, "w": 90, "h": 24, "line_id": 1, "word_id": 0},
            {"text": "key", "x": 145, "y": 161, "w": 55, "h": 24, "line_id": 0, "word_id": 2},
            {"text": "point", "x": 215, "y": 160, "w": 75, "h": 24, "line_id": 1, "word_id": 1},
        ]
        res = reconstruct_lines(words, img_width=600, img_height=400, max_passes=4)
        lines = res["text"].splitlines()
        self.assertEqual(lines, ["First sentence", "Second key point"])

    def test_two_column_preserve_reading_order(self):
        words = [
            # Row 1
            {"text": "Left1", "x": 50, "y": 100, "w": 80, "h": 24, "line_id": 0, "word_id": 0},
            {"text": "ColA", "x": 145, "y": 100, "w": 70, "h": 24, "line_id": 0, "word_id": 1},
            {"text": "Right1", "x": 650, "y": 100, "w": 90, "h": 24, "line_id": 1, "word_id": 0},
            {"text": "ColB", "x": 755, "y": 100, "w": 70, "h": 24, "line_id": 1, "word_id": 1},
            # Row 2
            {"text": "Left2", "x": 50, "y": 150, "w": 80, "h": 24, "line_id": 2, "word_id": 0},
            {"text": "EndA", "x": 145, "y": 150, "w": 70, "h": 24, "line_id": 2, "word_id": 1},
            {"text": "Right2", "x": 650, "y": 150, "w": 90, "h": 24, "line_id": 3, "word_id": 0},
            {"text": "EndB", "x": 755, "y": 150, "w": 70, "h": 24, "line_id": 3, "word_id": 1},
            # Row 3
            {"text": "Left3", "x": 50, "y": 200, "w": 80, "h": 24, "line_id": 4, "word_id": 0},
            {"text": "MoreA", "x": 145, "y": 200, "w": 75, "h": 24, "line_id": 4, "word_id": 1},
            {"text": "Right3", "x": 650, "y": 200, "w": 90, "h": 24, "line_id": 5, "word_id": 0},
            {"text": "MoreB", "x": 755, "y": 200, "w": 75, "h": 24, "line_id": 5, "word_id": 1},
            # Row 4
            {"text": "Left4", "x": 50, "y": 250, "w": 80, "h": 24, "line_id": 6, "word_id": 0},
            {"text": "LastA", "x": 145, "y": 250, "w": 75, "h": 24, "line_id": 6, "word_id": 1},
            {"text": "Right4", "x": 650, "y": 250, "w": 90, "h": 24, "line_id": 7, "word_id": 0},
            {"text": "LastB", "x": 755, "y": 250, "w": 75, "h": 24, "line_id": 7, "word_id": 1},
        ]
        res = reconstruct_lines(words, img_width=1000, img_height=400, mode="preserve_columns", max_passes=4)
        self.assertEqual(res["diagnostics"]["columns_detected"], 2)
        self.assertEqual(
            res["text"].splitlines(),
            ["Left1 ColA", "Left2 EndA", "Left3 MoreA", "Left4 LastA", "Right1 ColB", "Right2 EndB", "Right3 MoreB", "Right4 LastB"],
        )

    def test_tokens_to_text_preserves_newlines(self):
        p = OcrPipeline()
        sample = "Line one   has spaces\nLine two is here\n\nParagraph two starts here."
        toks = [t.to_dict() for t in p.tokenize_and_flag(sample)]
        rebuilt = p.tokens_to_text(toks)
        self.assertEqual(rebuilt, "Line one has spaces\nLine two is here\n\nParagraph two starts here.")


if __name__ == "__main__":
    unittest.main()

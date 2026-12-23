"""Security and cross-platform OCR tests for PlagGuard."""
import io
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import server
from shared_ocr import OcrPipeline


class TestPlagGuardHardening(unittest.TestCase):
    def test_static_path_blocks_traversal_and_prefix_trick(self):
        with tempfile.TemporaryDirectory() as tmp:
            static_dir = os.path.join(tmp, "static")
            sibling_dir = os.path.join(tmp, "static_private")
            os.makedirs(static_dir)
            os.makedirs(sibling_dir)
            ok_file = os.path.join(static_dir, "index.html")
            secret_file = os.path.join(sibling_dir, "secret.env")
            with open(ok_file, "w", encoding="utf-8") as fh:
                fh.write("ok")
            with open(secret_file, "w", encoding="utf-8") as fh:
                fh.write("secret")

            self.assertEqual(server.is_safe_static_path(static_dir, "/index.html"), os.path.realpath(ok_file))
            self.assertIsNone(server.is_safe_static_path(static_dir, "/../static_private/secret.env"))
            self.assertIsNone(server.is_safe_static_path(static_dir, "../../etc/passwd"))

    def test_read_json_enforces_size_limit_and_object_type(self):
        handler = server.PlagHandler.__new__(server.PlagHandler)
        handler.headers = {"Content-Length": str(server.MAX_BODY_BYTES + 10)}
        with self.assertRaises(server.PayloadTooLargeError):
            handler._read_json()

        handler.headers = {"Content-Length": "not-a-number"}
        with self.assertRaises(ValueError):
            handler._read_json()

        handler.headers = {"Content-Length": "2"}
        handler.rfile = io.BytesIO(b"[]")
        with self.assertRaises(ValueError):
            handler._read_json()

    def test_generic_ocr_skeleton_matching_and_tesseract_cli(self):
        ocr = OcrPipeline(extra_reference_words=["architecture"])
        toks = {t.text: t for t in ocr.tokenize_and_flag("arch1tecture clear")}
        self.assertTrue(toks["arch1tecture"].needs_approval)
        self.assertIn("architecture", toks["arch1tecture"].suggestions)
        self.assertFalse(toks["clear"].needs_approval)

        fake_proc = MagicMock(returncode=0, stdout="First row\nSecond row\n", stderr="")
        with patch.object(ocr, "_run_windows_ocr", return_value=None), \
             patch("shared_ocr.pipeline.shutil.which", return_value="/usr/bin/tesseract"), \
             patch("shared_ocr.pipeline.subprocess.run", return_value=fake_proc):
            res = ocr.extract_from_image_bytes(b"fake-image")
        self.assertTrue(res["used_real_ocr"])
        self.assertEqual(res["engine"], "tesseract-cli")


if __name__ == "__main__":
    unittest.main()

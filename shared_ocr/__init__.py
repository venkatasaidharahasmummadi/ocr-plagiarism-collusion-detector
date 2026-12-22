"""Shared reusable OCR package v2.0 (reused by CheckMate and PlagGuard)."""
from .pipeline import OcrPipeline, OcrToken, OcrSummary
from .layout import reconstruct_lines

__all__ = ["OcrPipeline", "OcrToken", "OcrSummary", "reconstruct_lines"]

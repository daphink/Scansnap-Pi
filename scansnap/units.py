"""Conversion between millimetres on the sheet and pixels at a scan resolution (dots per inch)."""
from __future__ import annotations

MM_PER_INCH = 25.4


def mm_to_px(mm: float, resolution: float) -> float:
    return mm * resolution / MM_PER_INCH


def px_to_mm(px: float, resolution: float) -> float:
    return px * MM_PER_INCH / resolution

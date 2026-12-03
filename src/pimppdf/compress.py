# SPDX-License-Identifier: AGPL-3.0-or-later
"""Image-quality reduction and size estimation.

The heavy functions are module-level so they can run in a separate
(spawned) process and never block the UI.
"""

from __future__ import annotations

import pymupdf

SAMPLE_THRESHOLD = 20  # above this page count, estimate on a sample
SAMPLE_SIZE = 8


def parameters(quality: int) -> dict:
    """Map a 10–100 % quality to image rewrite parameters."""
    q = max(10, min(100, quality)) / 100
    dpi_target = int(50 + 250 * q)          # 10 % → 75 dpi, 50 % → 175 dpi, 90 % → 275 dpi
    return {
        "dpi_target": dpi_target,
        "dpi_threshold": int(dpi_target * 1.1),
        "quality": int(30 + 65 * q),         # JPEG quality 36 … 95
    }


def _save(doc: pymupdf.Document) -> bytes:
    return doc.tobytes(garbage=3, deflate=True, deflate_images=True, deflate_fonts=True)


def compress(data: bytes, quality: int) -> bytes:
    doc = pymupdf.open(stream=data, filetype="pdf")
    if quality < 100:
        doc.rewrite_images(**parameters(quality))
    return _save(doc)


def _sample(data: bytes) -> tuple[bytes, bool]:
    doc = pymupdf.open(stream=data, filetype="pdf")
    n = doc.page_count
    if n <= SAMPLE_THRESHOLD:
        return data, False
    step = n / SAMPLE_SIZE
    doc.select(sorted({int(k * step) for k in range(SAMPLE_SIZE)}))
    return doc.tobytes(), True


def estimate(data: bytes, quality: int) -> tuple[int, bool]:
    """Return (estimated size in bytes, approximate?)."""
    if quality >= 100:
        return len(data), False
    sample, sampled = _sample(data)
    if not sampled:
        return len(compress(data, quality)), False
    before = len(_save(pymupdf.open(stream=sample, filetype="pdf")))
    after = len(compress(sample, quality))
    ratio = after / before if before else 1.0
    # Apply the ratio to the full document saved with the same options as the sample,
    # so an input saved without compression does not skew the estimate.
    baseline = len(_save(pymupdf.open(stream=data, filetype="pdf")))
    return int(baseline * min(ratio, 1.0)), True

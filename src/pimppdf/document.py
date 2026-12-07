# SPDX-License-Identifier: AGPL-3.0-or-later
"""PDF document model: pages, custom page names, history, save.

Kept free of GTK so it can be unit-tested headless.
"""

from __future__ import annotations

import itertools
import os
import tempfile
from typing import Callable, Iterable

import pymupdf

from . import forms
from .history import History

_ids = itertools.count(1)


def default_page_name(index: int) -> str:
    return f"Page {index + 1}"


def read_custom_names(doc: pymupdf.Document) -> list[str | None]:
    """Custom names are stored as prefix-only page labels (no numbering style)."""
    names: list[str | None] = [None] * doc.page_count
    try:
        rules = sorted(doc.get_page_labels(), key=lambda r: r.get("startpage", 0))
    except Exception:
        return names
    for pos, rule in enumerate(rules):
        start = rule.get("startpage", 0)
        end = rules[pos + 1]["startpage"] if pos + 1 < len(rules) else doc.page_count
        prefix = rule.get("prefix") or ""
        if prefix and not rule.get("style"):
            for i in range(start, min(end, doc.page_count)):
                names[i] = prefix
    return names


def write_custom_names(doc: pymupdf.Document, names: list[str | None]) -> None:
    """Persist names as page labels. Pages without a custom name keep their number."""
    if not any(names):
        return
    rules = []
    for i, name in enumerate(names):
        if name:
            rules.append({"startpage": i, "prefix": name, "style": "", "firstpagenum": 1})
        else:
            rules.append({"startpage": i, "prefix": "", "style": "D", "firstpagenum": i + 1})
    doc.set_page_labels(rules)


class PdfDocument:
    """An open PDF held in memory (opened from bytes, so the file is never locked)."""

    def __init__(self, doc: pymupdf.Document, path: str | None = None):
        self.id = next(_ids)
        self.doc = doc
        forms.normalize_radio_appearances(doc)
        self.path = path
        self.names: list[str | None] = read_custom_names(doc)
        # Bumped whenever page content may have changed (render caches key on it).
        self.revision = 0
        self._page_rev: dict[int, int] = {}  # page xref -> per-page content revision
        self._listeners: list[Callable[[], None]] = []
        self.history = History(self, on_change=self._emit)

    # ---- construction -------------------------------------------------
    @classmethod
    def open(cls, path: str) -> "PdfDocument":
        with open(path, "rb") as fh:
            data = fh.read()
        doc = pymupdf.open(stream=data, filetype="pdf")
        if doc.needs_pass:
            raise PermissionError("Document protégé par mot de passe")
        return cls(doc, os.path.abspath(path))

    @classmethod
    def from_bytes(cls, data: bytes, path: str | None = None) -> "PdfDocument":
        return cls(pymupdf.open(stream=data, filetype="pdf"), path)

    # ---- observers ----------------------------------------------------
    def connect(self, callback: Callable[[], None]) -> None:
        self._listeners.append(callback)

    def disconnect(self, callback: Callable[[], None]) -> None:
        if callback in self._listeners:
            self._listeners.remove(callback)

    def _emit(self) -> None:
        for cb in list(self._listeners):
            cb()

    # ---- queries ------------------------------------------------------
    @property
    def page_count(self) -> int:
        return self.doc.page_count

    def page_name(self, index: int) -> str:
        return self.names[index] or default_page_name(index)

    @property
    def is_modified(self) -> bool:
        return self.history.is_modified

    @property
    def file_name(self) -> str:
        return os.path.basename(self.path) if self.path else "Sans titre.pdf"

    def page_key(self, index: int) -> tuple[int, int, int]:
        """Stable identity of a page's content for caches."""
        xref = self.doc.page_xref(index)
        return (self.revision, xref, self._page_rev.get(xref, 0))

    def touch(self, index: int) -> None:
        """Mark a page's content (annotations, fields…) as changed."""
        xref = self.doc.page_xref(index)
        self._page_rev[xref] = self._page_rev.get(xref, 0) + 1

    def extract_pages(self, indices: Iterable[int]) -> bytes:
        """Return a standalone PDF with the given pages (in that order), names kept."""
        indices = list(indices)
        out = pymupdf.open()
        for i in indices:
            out.insert_pdf(self.doc, from_page=i, to_page=i)
        write_custom_names(out, [self.names[i] for i in indices])
        return out.tobytes(garbage=3, deflate=True)

    def to_bytes(self) -> bytes:
        write_custom_names(self.doc, self.names)
        return self.doc.tobytes(garbage=3, deflate=True)

    # ---- low-level mutations (used by commands only) ------------------
    def _reorder(self, order: list[int]) -> None:
        self.doc.select(order)
        self.names = [self.names[i] for i in order]

    def _insert_pdf(self, at: int, data: bytes) -> int:
        src = pymupdf.open(stream=data, filetype="pdf")
        count = src.page_count
        self.doc.insert_pdf(src, start_at=at)
        self.names[at:at] = read_custom_names(src)
        return count

    def _delete_range(self, start: int, count: int) -> None:
        self.doc.delete_pages(from_page=start, to_page=start + count - 1)
        del self.names[start:start + count]

    def _replace(self, data: bytes) -> None:
        self.doc = pymupdf.open(stream=data, filetype="pdf")
        if len(self.names) != self.doc.page_count:
            self.names = read_custom_names(self.doc)
        self.revision += 1

    # ---- persistence --------------------------------------------------
    def save(self, path: str | None = None) -> None:
        target = os.path.abspath(path or self.path)
        if not target:
            raise ValueError("Aucun chemin de sauvegarde")
        data = self.to_bytes()
        directory = os.path.dirname(target)
        fd, tmp = tempfile.mkstemp(prefix=".pimp-pdf-", suffix=".pdf", dir=directory)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            if os.path.exists(target):
                os.chmod(tmp, os.stat(target).st_mode & 0o777)
            os.replace(tmp, target)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        self.path = target
        self.history.mark_saved()

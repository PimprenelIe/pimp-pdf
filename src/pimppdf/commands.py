# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reversible page operations."""

from __future__ import annotations

from typing import Iterable

import pymupdf

from .document import PdfDocument, read_custom_names
from .history import Command


def move_order(page_count: int, indices: Iterable[int], target: int) -> list[int]:
    """New page order after moving ``indices`` so they sit before ``target``.

    ``target`` is an insertion position in the *current* numbering (0..page_count).
    """
    moved = sorted(set(indices))
    rest = [i for i in range(page_count) if i not in moved]
    pos = target - sum(1 for i in moved if i < target)
    return rest[:pos] + moved + rest[pos:]


class MovePages(Command):
    label = "Déplacer des pages"

    def __init__(self, indices: Iterable[int], target: int):
        self.indices = sorted(set(indices))
        self.target = target
        self._order: list[int] | None = None

    def do(self, document: PdfDocument) -> None:
        self._order = move_order(document.page_count, self.indices, self.target)
        document._reorder(self._order)

    def undo(self, document: PdfDocument) -> None:
        inverse = [0] * len(self._order)
        for new_pos, old_pos in enumerate(self._order):
            inverse[old_pos] = new_pos
        document._reorder(inverse)

    def new_positions(self) -> list[int]:
        """Positions of the moved pages after :meth:`do`."""
        return [self._order.index(i) for i in self.indices]


class InsertPages(Command):
    label = "Insérer des pages"

    def __init__(self, at: int, data: bytes):
        self.at = at
        self.data = data
        self.count = 0

    def do(self, document: PdfDocument) -> None:
        self.count = document._insert_pdf(self.at, self.data)

    def undo(self, document: PdfDocument) -> None:
        document._delete_range(self.at, self.count)


class DeletePages(Command):
    label = "Supprimer des pages"

    def __init__(self, indices: Iterable[int]):
        self.indices = sorted(set(indices))
        self._data: bytes | None = None

    def do(self, document: PdfDocument) -> None:
        self._data = document.extract_pages(self.indices)
        for i in reversed(self.indices):
            document._delete_range(i, 1)

    def undo(self, document: PdfDocument) -> None:
        src = pymupdf.open(stream=self._data, filetype="pdf")
        names = read_custom_names(src)
        for k, i in enumerate(self.indices):
            document.doc.insert_pdf(src, from_page=k, to_page=k, start_at=i)
            document.names.insert(i, names[k])


class RenamePage(Command):
    label = "Renommer la page"

    def __init__(self, index: int, new_name: str | None):
        self.index = index
        self.new_name = new_name or None
        self._old: str | None = None

    def do(self, document: PdfDocument) -> None:
        self._old = document.names[self.index]
        document.names[self.index] = self.new_name

    def undo(self, document: PdfDocument) -> None:
        document.names[self.index] = self._old


class ReplaceDocument(Command):
    """Swap the whole PDF content (compression, colour conversion…)."""

    def __init__(self, new_data: bytes, label: str = "Modifier le document"):
        self.new_data = new_data
        self.label = label
        self._old: bytes | None = None
        self._old_names: list[str | None] | None = None

    def do(self, document: PdfDocument) -> None:
        self._old = document.doc.tobytes()
        self._old_names = list(document.names)
        document._replace(self.new_data)
        if len(self._old_names) == document.page_count:
            document.names = list(self._old_names)

    def undo(self, document: PdfDocument) -> None:
        document._replace(self._old)
        document.names = list(self._old_names)


class RotatePages(Command):
    """Rotate pages by a multiple of 90° (lossless: /Rotate attribute only)."""

    def __init__(self, indices: Iterable[int], delta: int):
        self.indices = sorted(set(indices))
        self.delta = delta % 360
        self.label = "Pivoter à gauche" if self.delta == 270 else "Pivoter à droite" \
            if self.delta == 90 else "Pivoter"

    def _rotate(self, document: PdfDocument, delta: int) -> None:
        for i in self.indices:
            page = document.doc[i]
            page.set_rotation((page.rotation + delta) % 360)
            document.touch(i)

    def do(self, document: PdfDocument) -> None:
        self._rotate(document, self.delta)

    def undo(self, document: PdfDocument) -> None:
        self._rotate(document, -self.delta)


BOX_KEYS = ("CropBox", "TrimBox", "BleedBox", "ArtBox")


def crop_rect_from_margins(page: pymupdf.Page, margins: tuple[float, float, float, float]):
    """New CropBox (unrotated MediaBox coordinates, as ``set_cropbox`` expects).

    ``margins`` = (top, right, bottom, left) in points, *as seen on screen*
    (rotation applied), measured inward from the current crop; negative values
    enlarge it, up to the MediaBox.
    """
    top, right, bottom, left = margins
    visual = page.rect
    shown = pymupdf.Rect(visual.x0 + left, visual.y0 + top, visual.x1 - right, visual.y1 - bottom)
    if shown.is_empty:
        raise ValueError("Le recadrage ne laisse aucune surface visible.")
    unrotated = shown * page.derotation_matrix if page.rotation else shown
    unrotated.normalize()
    rect = unrotated + (page.cropbox.x0, page.cropbox.y0, page.cropbox.x0, page.cropbox.y0)
    rect = rect & page.mediabox
    if rect.width < 1 or rect.height < 1:
        raise ValueError("Le recadrage ne laisse aucune surface visible.")
    return rect


class CropPages(Command):
    """Set the visible area (CropBox) of pages; content is kept, so it is reversible.

    ``rects`` maps page index → new CropBox (unrotated MediaBox coordinates), or
    ``None`` to reset the page to its full MediaBox.
    """

    def __init__(self, rects: dict[int, pymupdf.Rect | None], label: str = "Recadrer"):
        self.rects = rects
        self.label = label
        self._old: dict[int, list[tuple[str, str, str]]] = {}

    def do(self, document: PdfDocument) -> None:
        doc = document.doc
        for i, rect in self.rects.items():
            page = doc[i]
            self._old[i] = [(key, *doc.xref_get_key(page.xref, key)) for key in BOX_KEYS]
            crop = pymupdf.Rect(rect) if rect is not None else page.mediabox
            page.set_cropbox(crop)
            # print boxes must stay inside the visible area
            for key, getter, setter in (("TrimBox", "trimbox", page.set_trimbox),
                                        ("BleedBox", "bleedbox", page.set_bleedbox),
                                        ("ArtBox", "artbox", page.set_artbox)):
                if doc.xref_get_key(page.xref, key)[0] != "null":
                    box = getattr(page, getter) & crop
                    if box.is_empty:
                        doc.xref_set_key(page.xref, key, "null")
                    else:
                        setter(box)
            document.touch(i)

    def undo(self, document: PdfDocument) -> None:
        doc = document.doc
        for i, keys in self._old.items():
            xref = doc[i].xref
            for key, kind, value in keys:
                doc.xref_set_key(xref, key, "null" if kind == "null" else value)
            document.touch(i)

# SPDX-License-Identifier: AGPL-3.0-or-later
"""Page rasterisation on the main loop (MuPDF documents are not thread-safe).

Requests are queued and processed one page per idle callback so the UI stays
responsive; stale requests (document changed meanwhile) are dropped.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Callable

import pymupdf
from gi.repository import Gdk, GLib

from .document import PdfDocument

PT_TO_PX = 96 / 72  # 100 % zoom = real size on a 96 dpi screen


def render_texture(document: PdfDocument, index: int, scale: float) -> Gdk.Texture:
    page = document.doc[index]
    pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False, annots=True)
    return Gdk.MemoryTexture.new(pix.width, pix.height, Gdk.MemoryFormat.R8G8B8,
                                 GLib.Bytes.new(pix.samples), pix.stride)


class Renderer:
    def __init__(self, document: PdfDocument, cache_size: int):
        self.document = document
        self._cache: OrderedDict[tuple, Gdk.Texture] = OrderedDict()
        self._cache_size = cache_size
        self._queue: OrderedDict[tuple, tuple[int, float, Callable]] = OrderedDict()
        self._source: int | None = None

    def _key(self, index: int, scale: float) -> tuple:
        return (*self.document.page_key(index), round(scale, 3))

    def cached(self, index: int, scale: float) -> Gdk.Texture | None:
        key = self._key(index, scale)
        tex = self._cache.get(key)
        if tex is not None:
            self._cache.move_to_end(key)
        return tex

    def request(self, index: int, scale: float, callback: Callable[[int, Gdk.Texture], None],
                urgent: bool = False) -> None:
        key = self._key(index, scale)
        if key in self._cache:
            callback(index, self._cache[key])
            return
        self._queue[key] = (index, scale, callback)
        if urgent:
            self._queue.move_to_end(key, last=False)
        if self._source is None:
            self._source = GLib.idle_add(self._process, priority=GLib.PRIORITY_LOW)

    def cancel_all(self) -> None:
        self._queue.clear()

    def clear(self) -> None:
        self._queue.clear()
        self._cache.clear()

    def _process(self) -> bool:
        while self._queue:
            key, (index, scale, callback) = self._queue.popitem(last=False)
            if index >= self.document.page_count or self._key(index, scale) != key:
                continue  # stale
            tex = render_texture(self.document, index, scale)
            self._cache[key] = tex
            while len(self._cache) > self._cache_size:
                self._cache.popitem(last=False)
            callback(index, tex)
            return True
        self._source = None
        return False

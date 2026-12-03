# SPDX-License-Identifier: AGPL-3.0-or-later
"""Discreet centimetre ruler drawn below the page view, aligned on the current page.

Drawn with GtkSnapshot (no pycairo dependency).
"""

from __future__ import annotations

from gi.repository import Graphene, Gtk, Pango

from .page_view import PageView
from .render import PT_TO_PX

PT_PER_CM = 72 / 2.54
HEIGHT = 20


class CmRuler(Gtk.Widget):
    __gtype_name__ = "PimpPdfRuler"

    def __init__(self, view: PageView):
        super().__init__()
        self.view = view
        self.add_css_class("cm-ruler")
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self._font = Pango.FontDescription.from_string("Sans 7")
        for signal in ("geometry-changed", "zoom-changed", "current-page-changed"):
            view.connect(signal, lambda *_: self.queue_draw())

    def do_measure(self, orientation, for_size):
        if orientation == Gtk.Orientation.VERTICAL:
            return HEIGHT, HEIGHT, -1, -1
        return 0, 0, -1, -1

    def do_snapshot(self, snapshot):
        view = self.view
        if not view.document or not view.pages:
            return
        origin = view.page_origin_in(self)
        if origin is None:
            return
        width = self.get_width()
        x0 = origin[0]
        page_pt = view.document.doc[view.current_page].rect.width
        px_per_cm = PT_PER_CM * PT_TO_PX * view.zoom
        page_px = page_pt * PT_TO_PX * view.zoom
        color = self.get_color()
        color.alpha = 0.55

        def line(x, y, w, h):
            snapshot.append_color(color, Graphene.Rect().init(x, y, w, h))

        def text(x, y, value):
            layout = self.create_pango_layout(value)
            layout.set_font_description(self._font)
            snapshot.save()
            snapshot.translate(Graphene.Point().init(x, y))
            snapshot.append_layout(layout, color)
            snapshot.restore()

        left, right = max(0, x0), min(width, x0 + page_px)
        if right > left:
            line(left, 0, right - left, 1)

        step = 0.1 if px_per_cm >= 30 else (0.5 if px_per_cm >= 12 else 1.0)
        label_every = 1 if px_per_cm >= 25 else (2 if px_per_cm >= 12 else 5)
        n = int(page_px / (px_per_cm * step)) + 1
        for k in range(n):
            cm = k * step
            x = round(x0 + cm * px_per_cm)
            if x < 0 or x > width:
                continue
            whole = abs(cm - round(cm)) < 1e-6
            half = abs(cm * 2 - round(cm * 2)) < 1e-6
            line(x, 0, 1, 8 if whole else (5 if half else 3))
            if whole and round(cm) % label_every == 0:
                text(x + 2, 6, str(round(cm)))
        text(min(width - 22, x0 + page_px + 4), 6, "cm")

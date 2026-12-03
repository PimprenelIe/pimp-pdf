# SPDX-License-Identifier: AGPL-3.0-or-later
"""Continuous page view with lazy rendering and zoom."""

from __future__ import annotations

from gi.repository import Gdk, GLib, GObject, Graphene, Gtk

from .document import PdfDocument
from .render import PT_TO_PX, Renderer

PAGE_SPACING = 16
MARGIN = 24
ZOOM_MIN, ZOOM_MAX = 0.1, 8.0
ZOOM_STEPS = [0.1, 0.25, 0.33, 0.5, 0.67, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0,
              2.5, 3.0, 4.0, 5.0, 6.0, 8.0]


class PageWidget(Gtk.Widget):
    __gtype_name__ = "PimpPdfPage"

    def __init__(self, view: "PageView", index: int):
        # Centered at its own size: pages of different widths share one column,
        # and a FILL alignment would stretch narrower pages to the widest one.
        super().__init__(halign=Gtk.Align.CENTER, valign=Gtk.Align.START)
        self.view = view
        self.index = index
        self.texture: Gdk.Texture | None = None
        self.add_css_class("pdf-page")
        self.set_overflow(Gtk.Overflow.HIDDEN)

    def page_size_px(self) -> tuple[int, int]:
        rect = self.view.document.doc[self.index].rect
        z = self.view.zoom * PT_TO_PX
        return max(1, round(rect.width * z)), max(1, round(rect.height * z))

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_measure(self, orientation, for_size):
        w, h = self.page_size_px()
        size = w if orientation == Gtk.Orientation.HORIZONTAL else h
        return size, size, -1, -1

    def do_snapshot(self, snapshot):
        w, h = self.get_width(), self.get_height()
        rect = Graphene.Rect().init(0, 0, w, h)
        white = Gdk.RGBA()
        white.parse("white")
        snapshot.append_color(white, rect)
        if self.texture is not None:
            snapshot.append_texture(self.texture, rect)


class PageView(Gtk.ScrolledWindow):
    __gtype_name__ = "PimpPdfPageView"
    __gsignals__ = {
        "current-page-changed": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
        "zoom-changed": (GObject.SignalFlags.RUN_FIRST, None, (float,)),
        "geometry-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self):
        super().__init__()
        self.document: PdfDocument | None = None
        self.renderer: Renderer | None = None
        self.zoom = 1.0
        self.current_page = 0
        self.pages: list[PageWidget] = []
        self.add_css_class("page-view")

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=PAGE_SPACING,
                           halign=Gtk.Align.CENTER, margin_top=MARGIN, margin_bottom=MARGIN,
                           margin_start=MARGIN, margin_end=MARGIN)
        self.set_child(self.box)

        for adj in (self.get_vadjustment(), self.get_hadjustment()):
            adj.connect("value-changed", self._on_scrolled)
            adj.connect("changed", self._on_scrolled)

        scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        scroll.connect("scroll", self._on_ctrl_scroll)
        self.add_controller(scroll)

        pinch = Gtk.GestureZoom.new()
        pinch.connect("begin", lambda *_: setattr(self, "_pinch_base", self.zoom))
        pinch.connect("scale-changed", lambda g, s: self.set_zoom(self._pinch_base * s))
        self.add_controller(pinch)
        self._pinch_base = 1.0
        self._visible_source: int | None = None

    # ---- document -----------------------------------------------------
    def set_document(self, document: PdfDocument | None) -> None:
        self.document = document
        self.renderer = Renderer(document, cache_size=48) if document else None
        self.rebuild()

    def rebuild(self) -> None:
        """Re-create page widgets after any structural change."""
        if self.renderer:
            self.renderer.cancel_all()
        for page in self.pages:
            self.box.remove(page)
        self.pages = []
        if not self.document:
            return
        for i in range(self.document.page_count):
            page = PageWidget(self, i)
            self.pages.append(page)
            self.box.append(page)
        self.current_page = min(self.current_page, max(0, len(self.pages) - 1))
        self._schedule_visible()

    # ---- zoom ---------------------------------------------------------
    def set_zoom(self, zoom: float, anchor: tuple[float, float] | None = None) -> None:
        zoom = max(ZOOM_MIN, min(ZOOM_MAX, zoom))
        if abs(zoom - self.zoom) < 1e-4:
            return
        vadj, hadj = self.get_vadjustment(), self.get_hadjustment()
        ax, ay = anchor if anchor else (hadj.get_page_size() / 2, vadj.get_page_size() / 2)
        ratio = zoom / self.zoom
        new_x = (hadj.get_value() + ax) * ratio - ax
        new_y = (vadj.get_value() + ay) * ratio - ay
        self.zoom = zoom
        for page in self.pages:
            page.queue_resize()
        self.emit("zoom-changed", zoom)

        def restore():
            hadj.set_value(new_x)
            vadj.set_value(new_y)
            self._schedule_visible()
            return False
        GLib.idle_add(restore, priority=GLib.PRIORITY_HIGH_IDLE + 20)

    def zoom_in(self) -> None:
        self.set_zoom(next((s for s in ZOOM_STEPS if s > self.zoom + 1e-3), ZOOM_MAX))

    def zoom_out(self) -> None:
        self.set_zoom(next((s for s in reversed(ZOOM_STEPS) if s < self.zoom - 1e-3), ZOOM_MIN))

    def _max_page_pt(self) -> tuple[float, float]:
        if not self.document or not self.document.page_count:
            return 595, 842
        rect = self.document.doc[self.current_page].rect
        return rect.width, rect.height

    def zoom_fit_width(self) -> None:
        width = self.get_width() - 2 * MARGIN - 16
        self.set_zoom(width / (self._max_page_pt()[0] * PT_TO_PX))

    def zoom_fit_page(self) -> None:
        w, h = self._max_page_pt()
        self.set_zoom(min((self.get_width() - 2 * MARGIN) / (w * PT_TO_PX),
                          (self.get_height() - 2 * MARGIN) / (h * PT_TO_PX)))
        GLib.idle_add(lambda: self.scroll_to_page(self.current_page) and False)

    def _on_ctrl_scroll(self, controller, dx, dy):
        state = controller.get_current_event_state()
        if not state & Gdk.ModifierType.CONTROL_MASK:
            return False
        event = controller.get_current_event()
        anchor = None
        if event is not None:
            ok, x, y = event.get_position()
            if ok:
                native = self.get_native()
                point = native.compute_point(self, Graphene.Point().init(x, y)) if native else (False, None)
                if point[0]:
                    anchor = (point[1].x, point[1].y)
        factor = 1.1 ** (-dy) if abs(dy) < 5 else (1.25 if dy < 0 else 0.8)
        self.set_zoom(self.zoom * factor, anchor)
        return True

    # ---- navigation ---------------------------------------------------
    def scroll_to_page(self, index: int) -> bool:
        if not (0 <= index < len(self.pages)):
            return False
        ok, point = self.pages[index].compute_point(self.box, Graphene.Point().init(0, 0))
        if ok:
            self.get_vadjustment().set_value(point.y + MARGIN - PAGE_SPACING / 2)
        return True

    def page_origin_in(self, widget: Gtk.Widget, index: int | None = None):
        """Top-left of a page in ``widget`` coordinates (or None)."""
        index = self.current_page if index is None else index
        if not (0 <= index < len(self.pages)):
            return None
        ok, point = self.pages[index].compute_point(widget, Graphene.Point().init(0, 0))
        return (point.x, point.y) if ok else None

    # ---- visibility & rendering ---------------------------------------
    def _on_scrolled(self, *_):
        self._schedule_visible()
        self.emit("geometry-changed")

    def _schedule_visible(self) -> None:
        if self._visible_source is None:
            self._visible_source = GLib.idle_add(self._update_visible)

    def _update_visible(self) -> bool:
        self._visible_source = None
        if not self.pages or not self.renderer:
            return False
        vadj = self.get_vadjustment()
        top, bottom = vadj.get_value(), vadj.get_value() + vadj.get_page_size()
        centre = (top + bottom) / 2
        scale = self.zoom * PT_TO_PX * self.get_scale_factor()
        current, best = self.current_page, None
        for page in self.pages:
            ok, point = page.compute_point(self.box, Graphene.Point().init(0, 0))
            if not ok:
                continue
            y0 = point.y + MARGIN
            y1 = y0 + page.get_height()
            margin = vadj.get_page_size()  # pre-render one screen ahead
            if y1 >= top - margin and y0 <= bottom + margin:
                cached = self.renderer.cached(page.index, scale)
                if cached is not None:
                    if page.texture is not cached:
                        page.texture = cached
                        page.queue_draw()
                else:
                    self.renderer.request(page.index, scale, self._on_rendered,
                                          urgent=y1 >= top and y0 <= bottom)
            elif page.texture is not None and (y1 < top - 3 * margin or y0 > bottom + 3 * margin):
                page.texture = None  # free memory far away
            distance = 0 if y0 <= centre <= y1 else min(abs(y0 - centre), abs(y1 - centre))
            if best is None or distance < best:
                best, current = distance, page.index
        if current != self.current_page:
            self.current_page = current
            self.emit("current-page-changed", current)
        return False

    def _on_rendered(self, index: int, texture: Gdk.Texture) -> None:
        if index < len(self.pages):
            page = self.pages[index]
            page.texture = texture
            page.queue_draw()

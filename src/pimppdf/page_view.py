# SPDX-License-Identifier: AGPL-3.0-or-later
"""Continuous page view with lazy rendering and zoom."""

from __future__ import annotations

import pymupdf
from gi.repository import Gdk, GLib, GObject, Graphene, Gsk, Gtk

from .document import PdfDocument
from .render import PT_TO_PX, Renderer

PAGE_SPACING = 16
MARGIN = 24
ZOOM_MIN, ZOOM_MAX = 0.1, 8.0
ZOOM_STEPS = [0.1, 0.25, 0.33, 0.5, 0.67, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0,
              2.5, 3.0, 4.0, 5.0, 6.0, 8.0]


HANDLE_FILL = Gdk.RGBA()
HANDLE_FILL.parse("white")

class PageWidget(Gtk.Widget):
    __gtype_name__ = "PimpPdfPage"

    def __init__(self, view: "PageView", index: int):
        # Centered at its own size: pages of different widths share one column,
        # and a FILL alignment would stretch narrower pages to the widest one.
        super().__init__(halign=Gtk.Align.CENTER, valign=Gtk.Align.START)
        self.view = view
        self.index = index
        self.texture: Gdk.Texture | None = None
        self.texture_xref = 0  # page object the texture was rendered from
        self.editor: Gtk.Widget | None = None  # inline text editor (child widget)
        self.editor_pos = (0.0, 0.0)
        self.editor_min = (0, 0)
        self.add_css_class("pdf-page")
        self.set_overflow(Gtk.Overflow.HIDDEN)

        click = Gtk.GestureClick.new()
        click.connect("pressed", lambda g, n, x, y: view._tool_event("press", self, x, y, n, g))
        click.connect("released", lambda g, n, x, y: view._tool_event("release", self, x, y, n, g))
        self.add_controller(click)
        drag = Gtk.GestureDrag.new()
        drag.connect("drag-begin", lambda g, x, y: view._tool_event("drag-begin", self, x, y, 0, g))
        drag.connect("drag-update", lambda g, dx, dy: view._tool_drag(self, g, dx, dy, False))
        drag.connect("drag-end", lambda g, dx, dy: view._tool_drag(self, g, dx, dy, True))
        self.add_controller(drag)
        motion = Gtk.EventControllerMotion.new()
        motion.connect("motion", lambda _m, x, y: view._tool_event("motion", self, x, y, 0, None))
        self.add_controller(motion)

    # ---- coordinates --------------------------------------------------
    @property
    def scale(self) -> float:
        return self.view.zoom * PT_TO_PX

    def to_page(self, x: float, y: float) -> pymupdf.Point:
        """Widget pixels → unrotated PDF page coordinates (what annotations/words use)."""
        page = self.view.document.doc[self.index]
        point = pymupdf.Point(x / self.scale, y / self.scale)
        return point * page.derotation_matrix if page.rotation else point

    def to_widget(self, rect) -> Graphene.Rect:
        """Unrotated page rectangle → widget pixels."""
        page = self.view.document.doc[self.index]
        r = pymupdf.Rect(rect)
        if page.rotation:
            r = r * page.rotation_matrix
        s = self.scale
        return Graphene.Rect().init(r.x0 * s, r.y0 * s, r.width * s, r.height * s)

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
        for layer in self.view.layers:  # view-only layers (SVG overlay, signature preview…)
            layer.snapshot_page(self, snapshot)
        for item in self.view.overlays.get(self.index, ()):
            r, rgba = item[0], item[1]
            kind = item[2] if len(item) > 2 else "fill"
            if kind == "frame":
                self._frame(snapshot, self.to_widget(r), rgba, 1.5)
            elif kind == "handle":  # fixed-size square centred on a point
                c = self.to_widget((r[0], r[1], r[0], r[1]))
                box = Graphene.Rect().init(c.get_x() - 5, c.get_y() - 5, 10, 10)
                snapshot.append_color(HANDLE_FILL, box)
                self._frame(snapshot, box, rgba, 1.5)
            else:
                snapshot.append_color(rgba, self.to_widget(r))
        if self.view.guides.get("show"):
            self._snapshot_guides(snapshot)
        if self.editor is not None:
            self.snapshot_child(self.editor, snapshot)

    # ---- inline editor child ----------------------------------------------
    def set_editor(self, widget: Gtk.Widget | None, x: float = 0, y: float = 0,
                   min_size: tuple[int, int] = (0, 0)) -> None:
        if self.editor is not None:
            self.editor.unparent()
        self.editor = widget
        self.editor_pos = (x, y)
        self.editor_min = min_size
        if widget is not None:
            widget.set_parent(self)
        self.queue_allocate()
        self.queue_draw()

    def editor_rect(self) -> Graphene.Rect | None:
        if self.editor is None:
            return None
        return Graphene.Rect().init(self.editor_pos[0], self.editor_pos[1],
                                    self.editor.get_width(), self.editor.get_height())

    def do_size_allocate(self, width, height, baseline):
        if self.editor is None:
            return
        _m, nat_w, _b, _b2 = self.editor.measure(Gtk.Orientation.HORIZONTAL, -1)
        w = max(nat_w, self.editor_min[0], 20)
        _m, nat_h, _b, _b2 = self.editor.measure(Gtk.Orientation.VERTICAL, w)
        h = max(nat_h, self.editor_min[1])
        x, y = self.editor_pos
        point = Graphene.Point().init(x, y)
        self.editor.allocate(int(w), int(h), -1, Gsk.Transform().translate(point))

    def _snapshot_guides(self, snapshot) -> None:
        """Trim / bleed / safety-margin lines, only on screen (never in the PDF)."""
        from .prepress import MM, page_guides
        page = self.view.document.doc[self.index]
        boxes = page_guides(page)
        trim = boxes["trim"]
        if page.rotation:  # page_guides already rotated; draw in rotated space
            to_px = lambda r: Graphene.Rect().init(r.x0 * self.scale, r.y0 * self.scale,  # noqa: E731
                                                   r.width * self.scale, r.height * self.scale)
        else:
            to_px = lambda r: self.to_widget(r)  # noqa: E731
        bleed_mm = self.view.guides.get("bleed_mm", 3)
        safety_mm = self.view.guides.get("safety_mm", 5)
        bleed = boxes["bleed"] if boxes["bleed"] != trim else trim + (-bleed_mm * MM, -bleed_mm * MM,
                                                                      bleed_mm * MM, bleed_mm * MM)
        safety = trim + (safety_mm * MM, safety_mm * MM, -safety_mm * MM, -safety_mm * MM)
        for rect, colour in ((bleed, "#e01b24"), (trim, "#1c71d8"), (safety, "#c061cb")):
            rgba = Gdk.RGBA()
            rgba.parse(colour)
            self._frame(snapshot, to_px(rect), rgba)

    @staticmethod
    def _frame(snapshot, r: Graphene.Rect, rgba: Gdk.RGBA, width: float = 1.0) -> None:
        x, y, w, h = r.get_x(), r.get_y(), r.get_width(), r.get_height()
        for rx, ry, rw, rh in ((x, y, w, width), (x, y + h - width, w, width),
                               (x, y, width, h), (x + w - width, y, width, h)):
            snapshot.append_color(rgba, Graphene.Rect().init(rx, ry, rw, rh))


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
        # page index -> [(unrotated rect, RGBA)] drawn over the page (selection preview…)
        self.overlays: dict[int, list] = {}
        # objects with snapshot_page(page_widget, snapshot), drawn above the page
        self.layers: list = []
        self.guides = {"show": False, "bleed_mm": 3.0, "safety_mm": 5.0}
        self.tool_controller = None  # set by the window (pimppdf.tools.ToolController)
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
        """Sync page widgets after a change (reused when the page count is unchanged,
        so the old rendering stays visible until the new one is ready)."""
        if self.renderer:
            self.renderer.cancel_all()
        if self.document and len(self.pages) == self.document.page_count:
            for i, page in enumerate(self.pages):
                page.index = i
                if page.texture_xref != self.document.doc.page_xref(i):
                    page.texture = None  # another page now: don't show a stale image
                elif page.texture is not None:
                    rect = self.document.doc[i].rect  # rotated / cropped: shape changed
                    tw, th = page.texture.get_width(), page.texture.get_height()
                    if abs(tw / max(th, 1) - rect.width / max(rect.height, 1)) > 0.01:
                        page.texture = None
                page.queue_resize()
                page.queue_draw()
            self._schedule_visible()
            return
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
                        page.texture_xref = self.document.doc.page_xref(page.index)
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

    # ---- tools ----------------------------------------------------------
    def _tool_event(self, kind: str, page: PageWidget, x: float, y: float, n_press: int, gesture):
        if self.tool_controller and self.document and page.index < self.document.page_count:
            self.tool_controller.event(kind, page, x, y, n_press, gesture)

    def _tool_drag(self, page: PageWidget, gesture, dx: float, dy: float, end: bool):
        ok, sx, sy = gesture.get_start_point()
        if ok:
            self._tool_event("drag-end" if end else "drag-update", page, sx + dx, sy + dy, 0, gesture)

    def set_overlay(self, index: int, rects) -> None:
        if rects:
            self.overlays[index] = rects
        else:
            self.overlays.pop(index, None)
        if 0 <= index < len(self.pages):
            self.pages[index].queue_draw()

    def redraw(self) -> None:
        for page in self.pages:
            page.queue_draw()

    def _on_rendered(self, index: int, texture: Gdk.Texture) -> None:
        if index < len(self.pages):
            page = self.pages[index]
            page.texture = texture
            page.texture_xref = self.document.doc.page_xref(index)
            page.queue_draw()

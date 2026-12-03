# SPDX-License-Identifier: AGPL-3.0-or-later
"""Crop tool: a resizable rectangle over the page plus a bar of margins in cm.

Cropping only changes the page's CropBox, so the hidden content is kept and
the operation can be undone or reset at any time.
"""

from __future__ import annotations

import pymupdf
from gi.repository import Adw, Gdk, Gtk

from .commands import CropPages, crop_rect_from_margins

CM_PER_PT = 2.54 / 72
HANDLE_PX = 9          # hit radius of a handle, in widget pixels
MIN_PT = 10            # smallest crop side, in points


def _rgba(r, g, b, a) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.red, c.green, c.blue, c.alpha = r, g, b, a
    return c


SHADE_RGBA = _rgba(0.1, 0.1, 0.12, 0.45)
FRAME_RGBA = _rgba(0.21, 0.52, 0.89, 1.0)

# handle name → (x factor, y factor) on the visual rectangle
HANDLES = {"nw": (0, 0), "n": (.5, 0), "ne": (1, 0), "e": (1, .5),
           "se": (1, 1), "s": (.5, 1), "sw": (0, 1), "w": (0, .5)}
CURSORS = {"nw": "nw-resize", "n": "n-resize", "ne": "ne-resize", "e": "e-resize",
           "se": "se-resize", "s": "s-resize", "sw": "sw-resize", "w": "w-resize",
           "move": "move", "new": "crosshair"}


class CropController:
    """State of the crop tool. Rectangles are kept in *visual* page coordinates
    (``page.rect``: rotation applied, origin at the current CropBox corner)."""

    def __init__(self, window):
        self.window = window
        self.index: int | None = None
        self.margins = (0.0, 0.0, 0.0, 0.0)  # top, right, bottom, left (pt, may be < 0)
        self._drag = None
        self.bar: CropBar | None = None

    @property
    def document(self):
        return self.window.document

    # ---- lifecycle ----------------------------------------------------------
    def activate(self) -> None:
        self.index = self.window.view.current_page
        self.margins = (0.0, 0.0, 0.0, 0.0)
        self._sync()

    def deactivate(self) -> None:
        self.index = None
        self._drag = None
        self.margins = (0.0, 0.0, 0.0, 0.0)

    def document_changed(self) -> None:
        if self.index is not None and self.index >= self.document.page_count:
            self.index = self.window.view.current_page
        self._sync()

    def escape(self) -> bool:
        """Cancel the pending rectangle; False when there was nothing to cancel."""
        if any(self.margins):
            self.margins = (0.0, 0.0, 0.0, 0.0)
            self._sync()
            return True
        return False

    # ---- geometry -----------------------------------------------------------
    def page(self) -> pymupdf.Page | None:
        if self.index is None or not self.document or self.index >= self.document.page_count:
            return None
        return self.document.doc[self.index]

    def visual_rect(self) -> pymupdf.Rect | None:
        page = self.page()
        if page is None:
            return None
        top, right, bottom, left = (max(m, 0) for m in self.margins)  # preview stays on the page
        r = page.rect
        rect = pymupdf.Rect(r.x0 + left, r.y0 + top, r.x1 - right, r.y1 - bottom)
        return rect if not rect.is_empty else pymupdf.Rect(r)

    def _set_visual(self, rect: pymupdf.Rect) -> None:
        r = self.page().rect
        self.margins = (rect.y0 - r.y0, r.x1 - rect.x1, r.y1 - rect.y1, rect.x0 - r.x0)
        self._sync()

    def _unrotated(self, page, rect: pymupdf.Rect) -> pymupdf.Rect:
        out = rect * page.derotation_matrix if page.rotation else pymupdf.Rect(rect)
        out.normalize()
        return out

    def overlay_items(self) -> dict[int, list]:
        page = self.page()
        rect = self.visual_rect()
        if page is None or rect is None:
            return {}
        full = page.rect
        items = []
        if any(self.margins):
            for shade in (pymupdf.Rect(full.x0, full.y0, full.x1, rect.y0),
                          pymupdf.Rect(full.x0, rect.y1, full.x1, full.y1),
                          pymupdf.Rect(full.x0, rect.y0, rect.x0, rect.y1),
                          pymupdf.Rect(rect.x1, rect.y0, full.x1, rect.y1)):
                if not shade.is_empty:
                    items.append((self._unrotated(page, shade), SHADE_RGBA, "fill"))
        items.append((self._unrotated(page, rect), FRAME_RGBA, "frame"))
        for fx, fy in HANDLES.values():
            p = pymupdf.Point(rect.x0 + fx * rect.width, rect.y0 + fy * rect.height)
            if page.rotation:
                p = p * page.derotation_matrix
            items.append(((p.x, p.y, p.x, p.y), FRAME_RGBA, "handle"))
        return {self.index: items}

    def _visual_point(self, page_widget, x, y) -> pymupdf.Point:
        s = page_widget.scale
        return pymupdf.Point(x / s, y / s)

    def _hit(self, page_widget, x, y) -> str:
        rect = self.visual_rect()
        s = page_widget.scale
        for name, (fx, fy) in HANDLES.items():
            hx, hy = (rect.x0 + fx * rect.width) * s, (rect.y0 + fy * rect.height) * s
            if abs(x - hx) <= HANDLE_PX and abs(y - hy) <= HANDLE_PX:
                return name
        if any(self.margins) and rect.contains(self._visual_point(page_widget, x, y)):
            return "move"
        return "new"

    # ---- events (forwarded by the ToolController) ----------------------------
    def event(self, kind, page_widget, x, y, gesture) -> None:
        if page_widget.index != self.index:
            if kind in ("press", "drag-begin"):
                self.index = page_widget.index  # start cropping another page
                self.margins = (0.0, 0.0, 0.0, 0.0)
                self._sync()
            else:
                if kind == "motion":
                    page_widget.set_cursor_from_name("crosshair")
                return
        if kind == "motion":
            name = CURSORS[self._drag["mode"]] if self._drag else CURSORS[self._hit(page_widget, x, y)]
            current = page_widget.get_cursor()
            if (current.get_name() if current else None) != name:
                page_widget.set_cursor_from_name(name)
        elif kind == "drag-begin":
            if gesture is not None:
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._drag = {"mode": self._hit(page_widget, x, y), "rect": self.visual_rect(),
                          "start": self._visual_point(page_widget, x, y)}
        elif kind == "drag-update" and self._drag:
            self._drag_to(self._visual_point(page_widget, x, y))
        elif kind == "drag-end" and self._drag:
            self._drag_to(self._visual_point(page_widget, x, y))
            self._drag = None

    def _drag_to(self, point: pymupdf.Point) -> None:
        d = self._drag
        full = self.page().rect
        point = pymupdf.Point(min(max(point.x, full.x0), full.x1), min(max(point.y, full.y0), full.y1))
        r = pymupdf.Rect(d["rect"])
        dx, dy = point.x - d["start"].x, point.y - d["start"].y
        mode = d["mode"]
        if mode == "new":
            r = pymupdf.Rect(d["start"], point)
            r.normalize()
            if r.width < MIN_PT or r.height < MIN_PT:
                return
        elif mode == "move":
            dx = min(max(dx, full.x0 - r.x0), full.x1 - r.x1)
            dy = min(max(dy, full.y0 - r.y0), full.y1 - r.y1)
            r = r + (dx, dy, dx, dy)
        else:
            if "w" in mode:
                r.x0 = min(r.x0 + dx, r.x1 - MIN_PT)
            if "e" in mode:
                r.x1 = max(r.x1 + dx, r.x0 + MIN_PT)
            if "n" in mode:
                r.y0 = min(r.y0 + dy, r.y1 - MIN_PT)
            if "s" in mode:
                r.y1 = max(r.y1 + dy, r.y0 + MIN_PT)
            r = r & full
        self._set_visual(r)

    # ---- actions ------------------------------------------------------------
    def set_margins(self, margins) -> None:
        self.margins = tuple(margins)
        self.window.tools.refresh_overlays()

    def targets(self, scope: int) -> list[int]:
        if scope == 1:
            return self.window.sidebar.selected_indices() or [self.index]
        if scope == 2:
            return list(range(self.document.page_count))
        return [self.index]

    def apply(self, scope: int = 0) -> None:
        if self.page() is None or not any(self.margins):
            self.window.toast("Tracez la zone à garder, ou saisissez des marges")
            return
        rects = {}
        try:
            for i in self.targets(scope):
                rects[i] = crop_rect_from_margins(self.document.doc[i], self.margins)
        except ValueError as exc:
            self.window.toast(f"Page {i + 1} : {exc}")
            return
        n = len(rects)
        self.window.run_command(CropPages(rects, "Recadrer" if n == 1 else f"Recadrer {n} pages"))
        self.margins = (0.0, 0.0, 0.0, 0.0)
        self._sync()
        self.window.toast(f"{n} page(s) recadrée(s) — Ctrl+Z pour annuler")

    def reset(self, scope: int = 0) -> None:
        if self.page() is None:
            return
        doc = self.document.doc
        pages = [i for i in self.targets(scope) if doc[i].cropbox != doc[i].mediabox]
        self.margins = (0.0, 0.0, 0.0, 0.0)
        if not pages:
            self._sync()
            self.window.toast("Aucun recadrage à retirer")
            return
        self.window.run_command(CropPages({i: None for i in pages}, "Retirer le recadrage"))
        self._sync()

    def _sync(self) -> None:
        self.window.tools.refresh_overlays()
        if self.bar is not None:
            self.bar.load(self.margins, self.page())


class CropBar(Gtk.Revealer):
    """Second thin bar shown with the crop tool: margins in cm, scope, actions."""

    __gtype_name__ = "PimpPdfCropBar"

    def __init__(self, crop: CropController):
        super().__init__(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, reveal_child=False)
        self.crop = crop
        crop.bar = self
        self._loading = False
        box = Gtk.Box(spacing=6, css_classes=["tool-strip", "text-style-bar"])
        box.append(Gtk.Label(label="Marges (cm)", css_classes=["dim-label"]))
        self.spins = []
        for label in ("Haut", "Droite", "Bas", "Gauche"):
            spin = Gtk.SpinButton.new_with_range(-100, 100, 0.1)
            spin.set_digits(1)
            spin.set_width_chars(4)
            spin.set_tooltip_text(f"Marge {label.lower()} retirée (négatif : agrandir)")
            spin.connect("value-changed", self._on_spin)
            spin.connect("activate", lambda *_: self._apply())
            box.append(Gtk.Label(label=label))
            box.append(spin)
            self.spins.append(spin)
        self.scope = Gtk.DropDown.new_from_strings(["Cette page", "Pages sélectionnées",
                                                    "Toutes les pages"])
        self.scope.set_tooltip_text("Pages auxquelles appliquer les mêmes marges")
        box.append(self.scope)
        self.size_label = Gtk.Label(css_classes=["dim-label", "caption"])
        box.append(self.size_label)
        box.append(Gtk.Box(hexpand=True))
        reset = Gtk.Button(label="Retirer le recadrage", css_classes=["flat"],
                           tooltip_text="Revenir à la page entière (zone d'origine)")
        reset.connect("clicked", lambda *_: self.crop.reset(self.scope.get_selected()))
        box.append(reset)
        apply = Gtk.Button(label="Recadrer", css_classes=["suggested-action"],
                           tooltip_text="Appliquer (Entrée) — Échap pour annuler")
        apply.connect("clicked", lambda *_: self._apply())
        box.append(apply)
        self.set_child(box)

    def _apply(self) -> None:
        self.crop.apply(self.scope.get_selected())

    def _on_spin(self, _spin) -> None:
        if self._loading:
            return
        self.crop.set_margins(tuple(s.get_value() / CM_PER_PT for s in self.spins))
        self._update_size()

    def load(self, margins, page) -> None:
        self._loading = True
        for spin, m in zip(self.spins, margins):
            spin.set_value(round(m * CM_PER_PT, 1))
        self._loading = False
        self._page = page
        self._update_size()

    def _update_size(self) -> None:
        page = getattr(self, "_page", None)
        if page is None:
            self.size_label.set_text("")
            return
        top, right, bottom, left = self.crop.margins
        w = (page.rect.width - left - right) * CM_PER_PT
        h = (page.rect.height - top - bottom) * CM_PER_PT
        self.size_label.set_text(f"page {self.crop.index + 1} → {w:.1f} × {h:.1f} cm")

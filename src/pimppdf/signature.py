# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hand-written signatures: create (draw / type / import), store, place, stamp.

Every signature is stored as a one-page PDF, so drawn and typed signatures
stay vectorial when stamped (``show_pdf_page``); imported images are embedded
as images. The stamp is made permanent in the page content.
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import uuid
from dataclasses import dataclass

import numpy as np
import pymupdf
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gsk, Gtk


MM = 72 / 25.4
DEFAULT_WIDTH_MM = 50
HANDLE_PX = 9
INK_COLORS = {"Noir": (0.05, 0.05, 0.1), "Bleu": (0.05, 0.2, 0.6)}

# handwriting-like fonts looked up with fontconfig (first ones found are offered)
HANDWRITING_FAMILIES = ("Caveat", "Dancing Script", "Kalam", "Satisfy", "Pacifico",
                        "Great Vibes", "Z003", "URW Chancery L", "TeX Gyre Chorus")


def signatures_dir() -> str:
    path = os.path.join(GLib.get_user_data_dir(), "pimp-pdf", "signatures")
    os.makedirs(path, exist_ok=True)
    return path


def list_signatures() -> list[str]:
    folder = signatures_dir()
    files = [os.path.join(folder, f) for f in os.listdir(folder) if f.endswith(".pdf")]
    return sorted(files, key=os.path.getmtime, reverse=True)


def save_signature(data: bytes) -> str:
    path = os.path.join(signatures_dir(), f"signature-{uuid.uuid4().hex[:10]}.pdf")
    with open(path, "wb") as f:
        f.write(data)
    return path


def handwriting_fonts() -> list[tuple[str, str]]:
    """[(family, font file)] of the handwriting fonts installed on this system."""
    if shutil.which("fc-match") is None:
        return []
    found: list[tuple[str, str]] = []
    for family in HANDWRITING_FAMILIES:
        try:
            out = subprocess.run(["fc-match", "-f", "%{family}\n%{file}", family],
                                 capture_output=True, text=True, timeout=5).stdout.split("\n")
        except (OSError, subprocess.SubprocessError):
            continue
        if len(out) >= 2 and family.lower() in out[0].lower() and out[1] \
                and out[1] not in (f for _, f in found) and out[1].lower().endswith((".ttf", ".otf")):
            found.append((family, out[1]))
    return found


# ---- building signature PDFs (pure, tested) --------------------------------------
def _trimmed(page: pymupdf.Page, margin: float = 2) -> bytes:
    """Single page PDF, cropped to the drawn content."""
    bbox = pymupdf.Rect()
    for d in page.get_drawings():
        bbox |= d["rect"]
    for b in page.get_text("blocks"):
        bbox |= pymupdf.Rect(b[:4])
    for img in page.get_image_info():
        bbox |= pymupdf.Rect(img["bbox"])
    if not bbox.is_empty:
        page.set_cropbox((bbox + (-margin, -margin, margin, margin)) & page.mediabox)
    return page.parent.tobytes(garbage=3, deflate=True)


def strokes_to_pdf(strokes: list[list[tuple[float, float]]], color=(0, 0, 0), width: float = 2.2) -> bytes:
    """Vector signature from pen strokes (points in pixels, 1 px = 1 pt)."""
    points = [p for s in strokes for p in s]
    if not points:
        raise ValueError("La signature est vide.")
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    x0, y0 = min(xs) - width * 2, min(ys) - width * 2
    doc = pymupdf.open()
    page = doc.new_page(width=max(xs) - x0 + width * 2, height=max(ys) - y0 + width * 2)
    shape = page.new_shape()
    for stroke in strokes:
        pts = [pymupdf.Point(x - x0, y - y0) for x, y in stroke]
        if len(pts) == 1:
            shape.draw_circle(pts[0], width / 2)
            shape.finish(color=color, fill=color, width=0)
            continue
        if len(pts) == 2:
            shape.draw_line(pts[0], pts[1])
        else:  # smooth curve through the midpoints, the points act as control points
            shape.draw_line(pts[0], (pts[0] + pts[1]) / 2)
            for a, b, c in zip(pts, pts[1:], pts[2:]):
                shape.draw_bezier((a + b) / 2, b, b, (b + c) / 2)
            shape.draw_line((pts[-2] + pts[-1]) / 2, pts[-1])
        shape.finish(color=color, width=width, lineCap=1, lineJoin=1, closePath=False)
    shape.commit()
    return _trimmed(page)


def text_to_pdf(text: str, font_file: str | None, color=(0, 0, 0), size: float = 36) -> bytes:
    """Typed signature in a handwriting font (embedded, vector)."""
    text = text.strip()
    if not text:
        raise ValueError("Tapez votre nom.")
    font = pymupdf.Font(fontfile=font_file) if font_file else pymupdf.Font("tiit")
    width = font.text_length(text, fontsize=size)
    doc = pymupdf.open()
    page = doc.new_page(width=width + size, height=size * 2)
    kwargs = {"fontfile": font_file, "fontname": "PimpSign"} if font_file else {"fontname": "tiit"}
    page.insert_text((size / 2, size * 1.3), text, fontsize=size, color=color, **kwargs)
    return _trimmed(page, margin=size * 0.15)


def image_to_pdf(path: str, remove_white: bool = True) -> bytes:
    """Signature from a picture (scan, photo); optionally makes the paper transparent."""
    pix = pymupdf.Pixmap(path)
    if pix.colorspace and pix.colorspace.n != 3:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    if remove_white:
        if pix.alpha:
            pix = pymupdf.Pixmap(pix, 0)  # drop alpha, rebuilt below
        rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
        lum = rgb.astype(np.float32).mean(axis=2)
        # paper (> 215) fully transparent, ink opaque, soft edge in between
        alpha = np.clip((215 - lum) * (255 / 60), 0, 255).astype(np.uint8)
        pix = pymupdf.Pixmap(pix, 1)
        pix.set_alpha(alpha.tobytes())
    doc = pymupdf.open()
    scale = 72 / 150  # assume ~150 dpi scans for the stored size
    page = doc.new_page(width=pix.width * scale, height=pix.height * scale)
    page.insert_image(page.rect, pixmap=pix)
    return doc.tobytes(garbage=3, deflate=True)


def stamp(data: bytes, index: int, visual_rect: pymupdf.Rect, signature: bytes) -> bytes:
    """Document bytes with ``signature`` drawn at ``visual_rect`` (screen orientation)."""
    doc = pymupdf.open(stream=data, filetype="pdf")
    page = doc[index]
    rect = visual_rect * page.derotation_matrix if page.rotation else pymupdf.Rect(visual_rect)
    rect.normalize()
    src = pymupdf.open(stream=signature, filetype="pdf")
    page.show_pdf_page(rect, src, 0, keep_proportion=True, rotate=page.rotation)
    return doc.tobytes(garbage=1, deflate=True)


def texture_of(signature: bytes, width_px: int) -> Gdk.Texture:
    page = pymupdf.open(stream=signature, filetype="pdf")[0]
    zoom = max(width_px, 1) / max(page.rect.width, 1)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=True)
    return Gdk.MemoryTexture.new(pix.width, pix.height, Gdk.MemoryFormat.R8G8B8A8,
                                 GLib.Bytes.new(pix.samples), pix.stride)


# ---- drawing pad ------------------------------------------------------------------
class DrawPad(Gtk.Widget):
    """Freehand pad (mouse, touch, stylus) drawn with GSK paths."""

    __gtype_name__ = "PimpPdfDrawPad"

    def __init__(self):
        super().__init__(hexpand=True, vexpand=True, css_classes=["signature-pad"])
        self.set_size_request(460, 180)
        self.strokes: list[list[tuple[float, float]]] = []
        self.color = INK_COLORS["Noir"]
        self.set_cursor_from_name("crosshair")
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._begin)
        drag.connect("drag-update", self._update)
        self.add_controller(drag)

    def _begin(self, gesture, x, y):
        self._origin = (x, y)
        self.strokes.append([(x, y)])
        self.queue_draw()

    def _update(self, gesture, dx, dy):
        x, y = self._origin[0] + dx, self._origin[1] + dy
        stroke = self.strokes[-1]
        if abs(stroke[-1][0] - x) + abs(stroke[-1][1] - y) >= 1.5:
            stroke.append((x, y))
            self.queue_draw()

    def clear(self) -> None:
        self.strokes.clear()
        self.queue_draw()

    def do_snapshot(self, snapshot):
        w, h = self.get_width(), self.get_height()
        white = Gdk.RGBA()
        white.parse("white")
        snapshot.append_color(white, Graphene.Rect().init(0, 0, w, h))
        guide = Gdk.RGBA()
        guide.parse("#c0bfbc")
        snapshot.append_color(guide, Graphene.Rect().init(24, h * 0.72, w - 48, 1))
        ink = Gdk.RGBA()
        ink.red, ink.green, ink.blue, ink.alpha = *self.color, 1.0
        stroke = Gsk.Stroke.new(2.2)
        stroke.set_line_cap(Gsk.LineCap.ROUND)
        stroke.set_line_join(Gsk.LineJoin.ROUND)
        for points in self.strokes:
            builder = Gsk.PathBuilder.new()
            builder.move_to(*points[0])
            if len(points) == 1:
                builder.line_to(points[0][0] + 0.1, points[0][1])
            for a, b in zip(points, points[1:]):
                builder.quad_to(a[0], a[1], (a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            builder.line_to(*points[-1])
            snapshot.append_stroke(builder.to_path(), stroke, ink)


# ---- creation dialog ------------------------------------------------------------------
class SignatureDialog(Adw.Dialog):
    """Draw, type or import a signature; saves it and starts placing it."""

    __gtype_name__ = "PimpPdfSignatureDialog"

    def __init__(self, window, field: tuple[int, pymupdf.Rect] | None = None):
        super().__init__(title="Nouvelle signature", content_width=560)
        self.window = window
        self.field = field  # signature field the result is meant for (page index, visual rect)
        self.image_path: str | None = None
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel = Gtk.Button(label="Annuler")
        cancel.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel)
        save = Gtk.Button(label="Enregistrer et placer", css_classes=["suggested-action"])
        save.connect("clicked", self._save)
        header.pack_end(save)
        self.stack = Adw.ViewStack()
        toolbar.add_top_bar(header)
        switcher = Adw.InlineViewSwitcher(stack=self.stack, halign=Gtk.Align.CENTER,
                                          margin_top=6, margin_bottom=2)
        toolbar.add_top_bar(switcher)
        self.banner = Adw.Banner(revealed=False)
        toolbar.add_top_bar(self.banner)

        # draw
        draw = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12,
                       margin_bottom=12, margin_start=12, margin_end=12)
        self.pad = DrawPad()
        frame = Gtk.Frame(child=self.pad)
        draw.append(frame)
        row = Gtk.Box(spacing=8)
        row.append(Gtk.Label(label="Signez avec la souris, le pavé tactile ou un stylet.",
                             css_classes=["dim-label", "caption"], hexpand=True, xalign=0))
        self.ink = Gtk.DropDown.new_from_strings(list(INK_COLORS))
        self.ink.connect("notify::selected", self._ink_changed)
        row.append(self.ink)
        clear = Gtk.Button(label="Effacer")
        clear.connect("clicked", lambda *_: self.pad.clear())
        row.append(clear)
        draw.append(row)
        self.stack.add_titled_with_icon(draw, "draw", "Dessiner", "document-edit-symbolic")

        # type
        typed = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12,
                        margin_bottom=12, margin_start=12, margin_end=12)
        self.name = Gtk.Entry(placeholder_text="Votre nom")
        self.name.connect("changed", lambda *_: self._preview_typed())
        typed.append(self.name)
        self.fonts = handwriting_fonts()
        names = [f for f, _ in self.fonts] or ["Times italique"]
        self.font = Gtk.DropDown.new_from_strings(names)
        self.font.connect("notify::selected", lambda *_: self._preview_typed())
        typed.append(self.font)
        self.typed_preview = Gtk.Picture(height_request=110, content_fit=Gtk.ContentFit.CONTAIN,
                                         css_classes=["signature-pad"])
        typed.append(self.typed_preview)
        if not self.fonts:
            typed.append(Gtk.Label(label="Aucune police manuscrite trouvée : installez par exemple "
                                         "la police « Caveat » pour un meilleur rendu.",
                                   wrap=True, xalign=0, css_classes=["dim-label", "caption"]))
        self.stack.add_titled_with_icon(typed, "type", "Taper", "insert-text-symbolic")

        # import
        imp = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12,
                      margin_bottom=12, margin_start=12, margin_end=12)
        choose = Gtk.Button(label="Choisir une image…", halign=Gtk.Align.START)
        choose.connect("clicked", self._choose_image)
        imp.append(choose)
        self.white = Gtk.CheckButton(label="Rendre le fond blanc transparent", active=True)
        self.white.connect("toggled", lambda *_: self._preview_image())
        imp.append(self.white)
        self.image_preview = Gtk.Picture(height_request=140, content_fit=Gtk.ContentFit.CONTAIN,
                                         css_classes=["signature-pad"])
        imp.append(self.image_preview)
        self.stack.add_titled_with_icon(imp, "import", "Importer", "image-x-generic-symbolic")

        toolbar.set_content(self.stack)
        self.set_child(toolbar)

    def _ink_changed(self, *_):
        self.pad.color = list(INK_COLORS.values())[self.ink.get_selected()]
        self.pad.queue_draw()
        self._preview_typed()

    def _font_file(self) -> str | None:
        return self.fonts[self.font.get_selected()][1] if self.fonts else None

    def _preview_typed(self) -> None:
        try:
            data = text_to_pdf(self.name.get_text(), self._font_file(), self.pad.color)
        except ValueError:
            self.typed_preview.set_paintable(None)
            return
        self.typed_preview.set_paintable(texture_of(data, 480))

    def _choose_image(self, _b) -> None:
        dialog = Gtk.FileDialog(title="Image de la signature")
        flt = Gtk.FileFilter(name="Images")
        flt.add_pixbuf_formats()
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dialog.set_filters(filters)

        def done(d, result):
            try:
                self.image_path = d.open_finish(result).get_path()
            except GLib.Error:
                return
            self._preview_image()
        dialog.open(self.window, None, done)

    def _preview_image(self) -> None:
        if not self.image_path:
            return
        try:
            self.image_preview.set_paintable(texture_of(image_to_pdf(self.image_path, self.white.get_active()), 480))
            self.banner.set_revealed(False)
        except Exception as exc:  # noqa: BLE001
            self.banner.set_title(f"Image illisible : {exc}")
            self.banner.set_revealed(True)

    def build(self) -> bytes:
        page = self.stack.get_visible_child_name()
        if page == "draw":
            return strokes_to_pdf(self.pad.strokes, self.pad.color)
        if page == "type":
            return text_to_pdf(self.name.get_text(), self._font_file(), self.pad.color)
        if not self.image_path:
            raise ValueError("Choisissez une image.")
        return image_to_pdf(self.image_path, self.white.get_active())

    def _save(self, _b) -> None:
        try:
            path = save_signature(self.build())
        except Exception as exc:  # noqa: BLE001
            self.banner.set_title(str(exc))
            self.banner.set_revealed(True)
            return
        self.close()
        self.window.signer.start(path, self.field)


# ---- placement on the page ------------------------------------------------------------
@dataclass
class Placement:
    path: str
    data: bytes
    index: int
    rect: pymupdf.Rect          # visual page coordinates (points)
    editing: tuple | None = None  # (nm, spec) of the placed signature being edited


class SignatureController:
    """Places a stored signature on a page (move / resize), then stamps it."""

    def __init__(self, window):
        self.window = window
        self.pending_path: str | None = None
        self.placement: Placement | None = None
        self._drag = None
        self._textures: dict[tuple[str, int], Gdk.Texture] = {}
        window.view.layers.append(self)

    @property
    def document(self):
        return self.window.document

    # ---- lifecycle ----------------------------------------------------------
    def start(self, path: str, field: tuple[int, pymupdf.Rect] | None = None) -> None:
        """Choose a signature: next click on a page drops it there.

        With ``field`` (page index, visual rectangle of a signature field) the signature is
        fitted into that field right away.
        """
        self.pending_path = path
        self.placement = None
        from .tools import SIGN
        self.window.select_tool(SIGN)
        index = field[0] if field else self.window.view.current_page
        page = self.document.doc[index]
        with open(path, "rb") as f:
            data = f.read()
        size = pymupdf.open(stream=data, filetype="pdf")[0].rect
        w = DEFAULT_WIDTH_MM * MM
        h = w * size.height / max(size.width, 1)
        full = page.rect
        # default spot: bottom right area of the current page
        x0 = max(full.x1 - w - 25 * MM, full.x0)
        y0 = max(full.y1 - h - 40 * MM, full.y0)
        rect = pymupdf.Rect(x0, y0, x0 + w, y0 + h)
        if field:
            box = pymupdf.Rect(field[1])
            ratio = min(box.width / max(size.width, 1), box.height / max(size.height, 1))
            w, h = size.width * ratio, size.height * ratio
            cx, cy = (box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2
            rect = pymupdf.Rect(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)
        self.placement = Placement(path, data, index, rect)
        self._changed()

    def deactivate(self) -> None:
        if self.placement is not None:
            self._restore(self.placement)
        self.placement = None
        self._drag = None
        self._changed()

    def _changed(self) -> None:
        self.window.view.redraw()
        bar = getattr(self.window, "sign_bar", None)
        if bar is not None:
            bar.update(self.placement)

    # ---- drawing (layer) ----------------------------------------------------
    def snapshot_page(self, page_widget, snapshot) -> None:
        p = self.placement
        if p is None or page_widget.index != p.index:
            return
        s = page_widget.scale
        r = Graphene.Rect().init(p.rect.x0 * s, p.rect.y0 * s, p.rect.width * s, p.rect.height * s)
        width_px = max(int(r.get_width() * page_widget.get_scale_factor()), 8)
        key = (p.path, width_px // 16)
        texture = self._textures.get(key)
        if texture is None:
            self._textures.clear()
            texture = self._textures[key] = texture_of(p.data, width_px)
        snapshot.append_texture(texture, r)
        blue = Gdk.RGBA()
        blue.parse("#3584e4")
        page_widget._frame(snapshot, r, blue, 1.5)
        white = Gdk.RGBA()
        white.parse("white")
        for fx, fy in ((0, 0), (1, 0), (1, 1), (0, 1)):
            box = Graphene.Rect().init(r.get_x() + fx * r.get_width() - 5,
                                       r.get_y() + fy * r.get_height() - 5, 10, 10)
            snapshot.append_color(white, box)
            page_widget._frame(snapshot, box, blue, 1.5)

    # ---- events -------------------------------------------------------------
    def _hit(self, page_widget, x, y) -> str | None:
        p = self.placement
        if p is None or page_widget.index != p.index:
            return None
        s = page_widget.scale
        r = p.rect
        for name, (cx, cy) in (("nw", (r.x0, r.y0)), ("ne", (r.x1, r.y0)),
                               ("se", (r.x1, r.y1)), ("sw", (r.x0, r.y1))):
            if abs(x - cx * s) <= HANDLE_PX and abs(y - cy * s) <= HANDLE_PX:
                return name
        if r.contains(pymupdf.Point(x / s, y / s)):
            return "move"
        return None

    def event(self, kind, page_widget, x, y, gesture) -> None:
        p = self.placement
        s = page_widget.scale
        point = pymupdf.Point(x / s, y / s)
        if kind == "motion":
            hit = self._drag["mode"] if self._drag else self._hit(page_widget, x, y)
            name = {"nw": "nw-resize", "ne": "ne-resize", "se": "se-resize", "sw": "sw-resize",
                    "move": "move"}.get(hit, "copy" if p is None and self.pending_path else "default")
            current = page_widget.get_cursor()
            if (current.get_name() if current else None) != name:
                page_widget.set_cursor_from_name(name)
            return
        if kind == "press":
            if self._hit(page_widget, x, y) is None and self.pending_path:
                # drop (or move) the signature where the user clicked
                self._drop(page_widget.index, point)
            return
        if kind == "drag-begin":
            hit = self._hit(page_widget, x, y)
            if hit and gesture is not None:
                gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self._drag = {"mode": hit, "rect": pymupdf.Rect(p.rect), "start": point} if hit else None
        elif kind in ("drag-update", "drag-end") and self._drag and p and page_widget.index == p.index:
            self._drag_to(point, page_widget)
            if kind == "drag-end":
                self._drag = None

    def _drop(self, index: int, point: pymupdf.Point) -> None:
        if self.placement is None:
            self.start(self.pending_path)
        p = self.placement
        w, h = p.rect.width, p.rect.height
        full = self.document.doc[index].rect
        x0 = min(max(point.x - w / 2, full.x0), full.x1 - w)
        y0 = min(max(point.y - h / 2, full.y0), full.y1 - h)
        p.index = index
        p.rect = pymupdf.Rect(x0, y0, x0 + w, y0 + h)
        self._changed()

    def _drag_to(self, point: pymupdf.Point, page_widget) -> None:
        d, p = self._drag, self.placement
        full = self.document.doc[p.index].rect
        r = pymupdf.Rect(d["rect"])
        dx, dy = point.x - d["start"].x, point.y - d["start"].y
        if d["mode"] == "move":
            dx = min(max(dx, full.x0 - r.x0), full.x1 - r.x1)
            dy = min(max(dy, full.y0 - r.y0), full.y1 - r.y1)
            p.rect = r + (dx, dy, dx, dy)
        else:  # resize from a corner, keeping the aspect ratio
            ratio = r.height / max(r.width, 1)
            anchor_x = r.x1 if "w" in d["mode"] else r.x0
            anchor_y = r.y1 if "n" in d["mode"] else r.y0
            width = abs(point.x - anchor_x)
            width = max(10 * MM, min(width, full.width))
            height = width * ratio
            x0 = anchor_x - width if "w" in d["mode"] else anchor_x
            y0 = anchor_y - height if "n" in d["mode"] else anchor_y
            p.rect = pymupdf.Rect(x0, y0, x0 + width, y0 + height)
        self._changed()

    # ---- stamping -------------------------------------------------------------
    def edit(self, index: int, nm: str, spec: dict) -> None:
        """Pick a placed signature up again (move / resize / drop it elsewhere)."""
        from .annotations import DeleteAnnot
        from .tools import SIGN
        page = self.document.doc[index]
        data = base64.b64decode(spec["data"])
        rect = pymupdf.Rect(spec["rect"]) * page.rotation_matrix
        rect.normalize()
        self.window.select_tool(SIGN)
        self.window.run_command(DeleteAnnot(index, nm, spec))  # hidden while it is being moved
        self.pending_path = f"edit:{nm}"
        self.placement = Placement(self.pending_path, data, index, rect, editing=(nm, spec))
        self._changed()

    def cancel(self) -> bool:
        p = self.placement
        if p is None:
            return False
        self.placement = None
        self._restore(p)
        self._changed()
        return True

    def _restore(self, p: Placement) -> None:
        """Put a signature picked up for editing back where it was (undo of the pick-up)."""
        from .annotations import DeleteAnnot
        stack = self.document.history._undo
        if p.editing and stack and isinstance(stack[-1], DeleteAnnot) and stack[-1].nm == p.editing[0]:
            self.document.history.undo()

    def apply(self) -> None:
        p = self.placement
        if p is None:
            self.window.toast("Cliquez sur la page pour placer la signature")
            return
        from .annotations import AddAnnot
        page = self.document.doc[p.index]
        rect = p.rect * page.derotation_matrix if page.rotation else pymupdf.Rect(p.rect)
        rect.normalize()
        spec = {"kind": "signature", "rect": [rect.x0, rect.y0, rect.x1, rect.y1],
                "data": base64.b64encode(p.data).decode("ascii")}
        try:
            self.window.run_command(AddAnnot(p.index, spec))
        except Exception as exc:  # noqa: BLE001
            self.window.error("Signature impossible", str(exc))
            return
        self.placement = None
        self.pending_path = None
        self._changed()
        from .tools import SELECT
        self.window.select_tool(SELECT)
        self.window.toast("Signature apposée — double-clic pour la modifier, Ctrl+Z pour annuler")


class SignBar(Gtk.Revealer):
    """Thin bar shown while placing a signature."""

    __gtype_name__ = "PimpPdfSignBar"

    def __init__(self, signer: SignatureController):
        super().__init__(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, reveal_child=False)
        self.signer = signer
        box = Gtk.Box(spacing=8, css_classes=["tool-strip", "text-style-bar"])
        self.label = Gtk.Label(xalign=0, hexpand=True, css_classes=["dim-label"])
        box.append(self.label)
        cancel = Gtk.Button(label="Annuler", css_classes=["flat"], tooltip_text="Échap")
        cancel.connect("clicked", lambda *_: self.signer.window.select_tool("select"))
        box.append(cancel)
        apply = Gtk.Button(label="Apposer la signature", css_classes=["suggested-action"],
                           tooltip_text="Entrée")
        apply.connect("clicked", lambda *_: self.signer.apply())
        box.append(apply)
        self.set_child(box)

    def update(self, placement: Placement | None) -> None:
        if placement is None:
            self.label.set_text("Cliquez sur une page pour y placer la signature.")
        else:
            self.label.set_text(
                f"Page {placement.index + 1} · {placement.rect.width / MM:.0f} × "
                f"{placement.rect.height / MM:.0f} mm — glissez pour déplacer, coins pour "
                "redimensionner, cliquez ailleurs pour la poser là.")


class SignMenuButton(Gtk.MenuButton):
    """“Signer” menu: saved signatures, new signature, digital certification."""

    __gtype_name__ = "PimpPdfSignMenuButton"

    def __init__(self, window):
        super().__init__(tooltip_text="Signer le document", css_classes=["flat"])
        self.window = window
        self.set_child(Adw.ButtonContent(icon_name="document-edit-symbolic", label="Signer"))
        self.popover = Gtk.Popover()
        self.set_popover(self.popover)
        self.popover.connect("show", lambda *_: self._build())

    def _build(self) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6,
                      margin_bottom=6, margin_start=6, margin_end=6)
        saved = list_signatures()
        if saved:
            box.append(Gtk.Label(label="Mes signatures", xalign=0, css_classes=["heading"]))
            for path in saved[:8]:
                row = Gtk.Box(spacing=4)
                try:
                    with open(path, "rb") as f:
                        texture = texture_of(f.read(), 220)
                except Exception:  # noqa: BLE001  (unreadable file: skip it)
                    continue
                pick = Gtk.Button(child=Gtk.Picture(paintable=texture, height_request=48,
                                                    width_request=200,
                                                    content_fit=Gtk.ContentFit.CONTAIN),
                                  tooltip_text="Placer cette signature", css_classes=["flat"])
                pick.connect("clicked", self._pick, path)
                row.append(pick)
                delete = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                                    tooltip_text="Supprimer cette signature enregistrée",
                                    css_classes=["flat", "circular"])
                delete.connect("clicked", self._delete, path)
                row.append(delete)
                box.append(row)
            box.append(Gtk.Separator())
        new = Gtk.Button(label="Nouvelle signature…", css_classes=["flat"])
        new.connect("clicked", self._new)
        box.append(new)
        certify = Gtk.Button(label="Certifier le document (signature numérique)…", css_classes=["flat"])
        certify.connect("clicked", self._certify)
        box.append(certify)
        self.popover.set_child(box)

    def _pick(self, _b, path: str) -> None:
        self.popover.popdown()
        self.window.signer.start(path)

    def _delete(self, _b, path: str) -> None:
        try:
            os.remove(path)
        except OSError:
            pass
        self._build()

    def _new(self, _b) -> None:
        self.popover.popdown()
        SignatureDialog(self.window).present(self.window)

    def _certify(self, _b) -> None:
        self.popover.popdown()
        from .certify import CertifyDialog
        CertifyDialog(self.window).present(self.window)

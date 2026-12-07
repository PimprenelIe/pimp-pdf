# SPDX-License-Identifier: AGPL-3.0-or-later
"""Undoable annotations (free text, highlight) and form field edits.

Annotations created by the app carry a unique /NM and a JSON copy of their
creation parameters (/PimpSpec) so they can be deleted, re-created and edited
reliably through undo/redo, even though re-creation changes their xref.
"""

from __future__ import annotations

import base64
import json
import uuid

import pymupdf

from . import forms
from .document import PdfDocument
from .history import Command

FONT = "helv"
FONTS = {"helv": "Helvetica", "tiro": "Times", "cour": "Courier"}
PDF_FONT_NAMES = {"helv": "Helv", "tiro": "TiRo", "cour": "Cour"}
LINE_HEIGHT = 1.25
PADDING = 2


def _str_obj(text: str) -> str:
    return "<" + text.encode("utf-16-be").hex() + ">" if not text.isascii() else \
        "(" + text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ")"


def text_box(point: tuple[float, float], text: str, fontsize: float, font: str = FONT) -> list[float]:
    """Rectangle (unrotated page coordinates) fitting ``text`` with top-left at ``point``."""
    lines = text.split("\n") or [""]
    width = max(pymupdf.get_text_length(line, fontname=font, fontsize=fontsize) for line in lines)
    height = len(lines) * fontsize * LINE_HEIGHT
    x, y = point
    return [x, y, x + width + 2 * PADDING + 2, y + height + 2 * PADDING]


def create_annot(page: pymupdf.Page, spec: dict, nm: str) -> pymupdf.Annot:
    kind = spec["kind"]
    if kind == "text":
        font = spec.get("font", FONT)
        annot = page.add_freetext_annot(pymupdf.Rect(spec["rect"]), spec["text"],
                                        fontsize=spec["fontsize"], fontname=PDF_FONT_NAMES[font],
                                        text_color=tuple(spec["color"]), align=spec.get("align", 0))
        annot.set_border(width=0)
        annot.update(fontsize=spec["fontsize"], text_color=tuple(spec["color"]))
    elif kind == "signature":
        rect = pymupdf.Rect(spec["rect"])
        sheet = pymupdf.open(stream=base64.b64decode(spec["data"]), filetype="pdf")[0]
        zoom = min(max(rect.width * 4 / max(sheet.rect.width, 1), 1.0), 8.0)  # stays sharp when zoomed
        annot = page.add_stamp_annot(rect, stamp=sheet.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=True))
    elif kind == "highlight":
        quads = [pymupdf.Rect(r).quad for r in spec["rects"]]
        annot = page.add_highlight_annot(quads=quads)
        annot.set_colors(stroke=tuple(spec["color"]))
        annot.update()
    else:
        raise ValueError(f"Annotation inconnue : {kind}")
    doc = page.parent
    doc.xref_set_key(annot.xref, "NM", _str_obj(nm))
    # Page coordinates are relative to the CropBox: remember its origin so the
    # spec stays valid after the page is cropped (see annot_spec).
    origin = page.cropbox_position
    stored = dict(spec, origin=[origin.x, origin.y])
    doc.xref_set_key(annot.xref, "PimpSpec", _str_obj(json.dumps(stored, ensure_ascii=True)))
    return annot


def shift_spec(spec: dict, dx: float, dy: float) -> dict:
    """Spec translated by (dx, dy) (text box or highlight line rectangles)."""
    out = dict(spec)
    if "rect" in spec:
        x0, y0, x1, y1 = spec["rect"]
        out["rect"] = [x0 + dx, y0 + dy, x1 + dx, y1 + dy]
    if "rects" in spec:
        out["rects"] = [[x0 + dx, y0 + dy, x1 + dx, y1 + dy] for x0, y0, x1, y1 in spec["rects"]]
    return out


def find_annot(page: pymupdf.Page, nm: str) -> pymupdf.Annot | None:
    for annot in page.annots():
        if annot.info.get("id") == nm:
            return annot
    return None


def annot_spec(page: pymupdf.Page, annot: pymupdf.Annot) -> dict | None:
    """Creation parameters of an annotation made by the app (None otherwise)."""
    kind, value = page.parent.xref_get_key(annot.xref, "PimpSpec")
    if kind != "string":
        return None
    try:
        spec = json.loads(value)
    except ValueError:
        return None
    ox, oy = spec.pop("origin", (0.0, 0.0))
    current = page.cropbox_position
    if (ox, oy) != (current.x, current.y):  # cropped since creation
        spec = shift_spec(spec, ox - current.x, oy - current.y)
    return spec


def app_annot_at(page: pymupdf.Page, point: pymupdf.Point, kinds=("text", "highlight")):
    """Topmost app-created annotation under ``point`` → (nm, spec) or None."""
    for annot in reversed(list(page.annots())):
        spec = annot_spec(page, annot)
        if spec and spec["kind"] in kinds:
            rects = spec["rects"] if spec["kind"] == "highlight" else [spec["rect"]]
            if any(pymupdf.Rect(r).contains(point) for r in rects):
                return annot.info.get("id"), spec
    return None


def text_spec(origin, text: str, style: dict) -> dict:
    """Free-text spec from a top-left origin, the text and a style dict."""
    font = style.get("font", FONT)
    return {"kind": "text", "rect": text_box(origin, text, style["fontsize"], font), "text": text,
            "fontsize": style["fontsize"], "color": list(style["color"]), "font": font,
            "align": style.get("align", 0)}


def moved_spec(spec: dict, dx: float, dy: float) -> dict:
    return shift_spec(spec, dx, dy)


class AddAnnot(Command):
    def __init__(self, index: int, spec: dict):
        self.index = index
        self.spec = spec
        self.nm = f"pimp-{uuid.uuid4().hex[:12]}"
        self.label = {"text": "Ajouter un texte", "signature": "Signer"}.get(spec["kind"], "Surligner")

    def do(self, document: PdfDocument) -> None:
        create_annot(document.doc[self.index], self.spec, self.nm)
        document.touch(self.index)

    def undo(self, document: PdfDocument) -> None:
        page = document.doc[self.index]
        annot = find_annot(page, self.nm)
        if annot:
            page.delete_annot(annot)
        document.touch(self.index)


class DeleteAnnot(Command):
    label = "Supprimer l'annotation"

    def __init__(self, index: int, nm: str, spec: dict):
        self.index, self.nm, self.spec = index, nm, spec

    def do(self, document: PdfDocument) -> None:
        page = document.doc[self.index]
        annot = find_annot(page, self.nm)
        if annot:
            page.delete_annot(annot)
        document.touch(self.index)

    def undo(self, document: PdfDocument) -> None:
        create_annot(document.doc[self.index], self.spec, self.nm)
        document.touch(self.index)


class EditAnnot(Command):
    def __init__(self, index: int, nm: str, old_spec: dict, new_spec: dict, label: str = ""):
        self.index, self.nm, self.old, self.new = index, nm, old_spec, new_spec
        self.label = label or "Modifier l'annotation"

    def _swap(self, document: PdfDocument, spec: dict) -> None:
        page = document.doc[self.index]
        annot = find_annot(page, self.nm)
        if annot:
            page.delete_annot(annot)
        create_annot(page, spec, self.nm)
        document.touch(self.index)

    def do(self, document: PdfDocument) -> None:
        self._swap(document, self.new)

    def undo(self, document: PdfDocument) -> None:
        self._swap(document, self.old)


# ---- forms ---------------------------------------------------------------
def find_widget(page: pymupdf.Page, xref: int) -> pymupdf.Widget | None:
    for widget in page.widgets():
        if widget.xref == xref:
            return widget
    return None


def widget_at(page: pymupdf.Page, point: pymupdf.Point) -> pymupdf.Widget | None:
    for widget in page.widgets():
        if widget.rect.contains(point):
            return widget
    return None


def set_widget_value(page: pymupdf.Page, xref: int, value) -> None:
    widget = find_widget(page, xref)
    if widget is None:
        raise LookupError("Champ introuvable")
    if widget.field_type == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
        # value True = select this button (siblings are switched off by PyMuPDF)
        widget.field_value = widget.on_state() if value else "Off"
    elif widget.field_type == pymupdf.PDF_WIDGET_TYPE_CHECKBOX:
        widget.field_value = widget.on_state() if value else "Off"
    else:
        forms.set_value(widget, value)
        return
    widget.update()


def widget_value(widget: pymupdf.Widget):
    if widget.field_type in (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON):
        return widget.field_value not in (False, "Off", "", None)
    return widget.field_value


class SetFieldValue(Command):
    label = "Remplir le champ"

    def __init__(self, index: int, xref: int, new_value):
        self.index, self.xref, self.new = index, xref, new_value
        self.old = None
        self.name = ""
        self._toggle = False
        self._radio_group: list[tuple[int, bool]] = []
        self._touched: set[int] = {index}

    def _refresh(self, document: PdfDocument, value) -> None:
        """Keep same-named fields and calculated fields in step, then invalidate pages."""
        if not self._toggle:
            self._touched |= forms.propagate(document.doc, self.xref, self.name, value)
        self._touched |= forms.recalculate(document.doc)
        for index in self._touched:
            document.touch(index)

    def do(self, document: PdfDocument) -> None:
        page = document.doc[self.index]
        widget = find_widget(page, self.xref)
        self.old = widget_value(widget)
        self.name = widget.field_name
        self._toggle = widget.field_type in forms.TOGGLES
        if widget.field_type == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
            self._radio_group = [(w.xref, widget_value(w)) for w in page.widgets()
                                 if w.field_name == widget.field_name]
        set_widget_value(page, self.xref, self.new)
        self._refresh(document, self.new)

    def undo(self, document: PdfDocument) -> None:
        page = document.doc[self.index]
        if self._radio_group:
            for xref, value in self._radio_group:
                if value:
                    set_widget_value(page, xref, True)
            if not any(v for _x, v in self._radio_group):
                set_widget_value(page, self.xref, False)
        else:
            set_widget_value(page, self.xref, self.old)
        self._refresh(document, self.old)


class ResetForm(Command):
    """Put every field back to its default value (one undo step)."""

    label = "Réinitialiser le formulaire"

    def __init__(self):
        self._subs: list[SetFieldValue] = []
        self._radios: list[tuple[int, int]] = []

    def do(self, document: PdfDocument) -> None:
        self._subs, self._radios = [], []
        doc = document.doc
        todo = []
        for page in doc:
            for w in page.widgets():
                todo.append((page.number, w.xref, w.field_type, widget_value(w),
                             forms.default_value(doc, w)))
        for index, xref, ftype, value, default in todo:
            if ftype == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON and value:
                forms.clear_radio_group(doc, xref)
                self._radios.append((index, xref))
                document.touch(index)
            elif ftype == pymupdf.PDF_WIDGET_TYPE_CHECKBOX and value:
                self._push(document, SetFieldValue(index, xref, False))
            elif ftype in (pymupdf.PDF_WIDGET_TYPE_TEXT, *forms.CHOICES) and (value or "") != default:
                self._push(document, SetFieldValue(index, xref, default))

    def _push(self, document: PdfDocument, sub: SetFieldValue) -> None:
        sub.do(document)
        self._subs.append(sub)

    def undo(self, document: PdfDocument) -> None:
        for sub in reversed(self._subs):
            sub.undo(document)
        for index, xref in self._radios:
            set_widget_value(document.doc[index], xref, True)
            document.touch(index)

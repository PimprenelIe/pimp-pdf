# SPDX-License-Identifier: AGPL-3.0-or-later
"""Create, move, edit and delete form fields in a PDF (model and reversible commands, no GTK).

A field is described by a *spec* dict (``make_spec``). A radio group is one field made of
several buttons: ``rect`` is the bounding box of the whole group and ``options`` the
text of each button, so it is created, moved and deleted as a unit.
"""

from __future__ import annotations

import re
import unicodedata

import pymupdf

from . import forms
from .document import PdfDocument
from .history import Command

TEXT, MULTILINE, NUMBER, DATE, PASSWORD, CHECKBOX, RADIO, COMBOBOX, LISTBOX = (
    "text", "multiline", "number", "date", "password", "checkbox", "radio", "combobox", "listbox")

_T = pymupdf.PDF_WIDGET_TYPE_TEXT
# kind -> (label, PyMuPDF type, default size in pt)
KINDS = {
    TEXT: ("Texte", _T, (160, 20)),
    MULTILINE: ("Zone de texte", _T, (200, 60)),
    NUMBER: ("Nombre", _T, (100, 20)),
    DATE: ("Date", _T, (100, 20)),
    PASSWORD: ("Mot de passe", _T, (160, 20)),
    CHECKBOX: ("Case à cocher", pymupdf.PDF_WIDGET_TYPE_CHECKBOX, (14, 14)),
    RADIO: ("Boutons radio", pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON, (14, 14)),
    COMBOBOX: ("Liste déroulante", pymupdf.PDF_WIDGET_TYPE_COMBOBOX, (160, 20)),
    LISTBOX: ("Liste", pymupdf.PDF_WIDGET_TYPE_LISTBOX, (160, 60)),
}
SQUARE = (CHECKBOX,)
CHOICES = (COMBOBOX, LISTBOX)
WITH_OPTIONS = CHOICES + (RADIO,)
MIN_SIZE = 8.0
RADIO_SIDE = 14.0
RADIO_STEP = 20.0
DEFAULT_OPTIONS = ("Option 1", "Option 2")

# base-14 fonts a field can use (PDF name -> label)
FONTS = {"Helv": "Helvetica", "TiRo": "Times", "Cour": "Courier"}
ALIGNMENTS = ("Gauche", "Centré", "Droite")
TEXTUAL = (TEXT, MULTILINE, NUMBER, DATE, PASSWORD, COMBOBOX, LISTBOX)  # kinds that show text
DEFAULT_STYLE = {"font": "Helv", "fontsize": 11.0, "color": (0.0, 0.0, 0.0),
                 "fill": (0.93, 0.95, 1.0), "border": (0.2, 0.2, 0.2), "border_width": 1.0, "align": 0}

_NUMBER_FORMAT = 'AFNumber_Format(2,0,0,0,"",true);'
_DATE_FORMAT = 'AFDate_FormatEx("dd/mm/yyyy");'
_RADIO_FLAGS = (1 << 15) | (1 << 14)  # radio + no toggle off


# ---- naming ---------------------------------------------------------------------
def slug(text: str) -> str:
    """ASCII identifier from a label: ``Date de naissance`` -> ``date_de_naissance``."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "_", ascii_text).strip("_").lower()


def field_names(doc: pymupdf.Document, skip: set[int] | None = None) -> set[str]:
    skip = skip or set()
    return {w.field_name for page in doc for w in page.widgets() if w.xref not in skip}


def unique_name(doc: pymupdf.Document, base: str, skip: set[int] | None = None) -> str:
    """``base`` or ``base_2``, ``base_3``… so that no other field shares the name.

    ``skip`` lists widgets (xrefs) that do not count, e.g. the field being edited.
    """
    base = slug(base) or "champ"
    taken = field_names(doc, skip)
    if base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"


def default_name(doc: pymupdf.Document, kind: str, label: str = "") -> str:
    return unique_name(doc, label or KINDS[kind][0])


# ---- reading existing fields -------------------------------------------------------
def kind_of(widget: pymupdf.Widget) -> str | None:
    """Builder kind of a widget, or ``None`` for types the builder does not handle."""
    ftype = widget.field_type
    if ftype == _T:
        if widget.field_flags & forms.FLAG_PASSWORD:
            return PASSWORD
        if widget.field_flags & forms.FLAG_MULTILINE:
            return MULTILINE
        return {"date": DATE, "number": NUMBER}.get(forms.text_kind(widget), TEXT)
    return next((k for k, (_l, t, _s) in KINDS.items() if t == ftype and t != _T), None)


def is_supported(widget: pymupdf.Widget) -> bool:
    return kind_of(widget) is not None


def group_of(page: pymupdf.Page, widget: pymupdf.Widget) -> list[pymupdf.Widget]:
    """The widgets that move together: all buttons of a radio group, else the widget itself."""
    if widget.field_type == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
        return sorted((w for w in page.widgets() if w.field_type == widget.field_type
                       and w.field_name == widget.field_name), key=lambda w: (w.rect.y0, w.rect.x0))
    return [widget]


def bounds(widgets) -> pymupdf.Rect:
    rect = pymupdf.Rect(widgets[0].rect)
    for w in widgets[1:]:
        rect |= w.rect
    return rect


def field_at(page: pymupdf.Page, point: pymupdf.Point) -> pymupdf.Widget | None:
    return next((w for w in page.widgets() if w.rect.contains(point) and is_supported(w)), None)


def find(page: pymupdf.Page, xref: int) -> pymupdf.Widget | None:
    return next((w for w in page.widgets() if w.xref == xref), None)


def option_text(doc: pymupdf.Document, widget: pymupdf.Widget) -> str:
    """Text of one radio button (stored in its /TU), else its export value."""
    kind, value = doc.xref_get_key(widget.xref, "TU")
    return value if kind == "string" and value else widget.on_state()


def field_label(doc: pymupdf.Document, widget: pymupdf.Widget) -> str:
    """The field's label (/TU); for a radio button, the one of its group (not the button's)."""
    if widget.field_type == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
        kind, value = doc.xref_get_key(widget.xref, "Parent/TU")
        return value if kind == "string" else ""
    return widget.field_label or ""


def _color(value) -> tuple | None:
    """A comparable colour: 3 floats rounded, or None (no colour)."""
    return tuple(round(float(c), 3) for c in value) if value and len(value) == 3 else None


def make_style(**changes) -> dict:
    """``DEFAULT_STYLE`` with ``changes`` applied (colours normalised; ``None`` = none)."""
    style = {**DEFAULT_STYLE, **changes}
    for key in ("color", "fill", "border"):
        style[key] = _color(style[key])
    style["color"] = style["color"] or DEFAULT_STYLE["color"]
    style["fontsize"] = float(style["fontsize"])
    style["border_width"] = float(style["border_width"])
    return style


def style_of(doc: pymupdf.Document, widget: pymupdf.Widget) -> dict:
    border = _color(widget.border_color)
    return make_style(font=widget.text_font if widget.text_font in FONTS else "Helv",
                      fontsize=widget.text_fontsize or 0.0, color=widget.text_color,
                      fill=widget.fill_color, border=border,
                      border_width=widget.border_width if border and widget.border_width else 1.0,
                      align=forms.alignment(doc, widget))


def make_spec(kind: str, name: str, rect, *, label: str = "", required: bool = False,
              readonly: bool = False, options=(), style: dict | None = None) -> dict:
    return {"kind": kind, "name": name, "label": label, "rect": tuple(rect), "required": required,
            "readonly": readonly, "options": [o for o in options if o],
            "style": make_style(**(style or {}))}


def spec_of(page: pymupdf.Page, widget: pymupdf.Widget) -> dict:
    members = group_of(page, widget)
    kind = kind_of(widget)
    if kind == RADIO:
        options = [option_text(page.parent, w) for w in members]
    else:
        # an option may be a (label, export value) pair: only the label is kept
        options = [o[0] if isinstance(o, (tuple, list)) else o
                   for o in (widget.choice_values or ())] if kind in CHOICES else []
    return make_spec(kind, widget.field_name, bounds(members), label=field_label(page.parent, widget),
                     required=forms.is_required(widget), readonly=forms.is_readonly(widget),
                     options=options, style=style_of(page.parent, members[0]))


# ---- geometry ------------------------------------------------------------------------
def normalize_rect(kind: str, rect, page_rect: pymupdf.Rect, n_options: int = 0,
                   size: tuple[float, float] | None = None) -> pymupdf.Rect:
    """Clamp a dragged rectangle to the page; a plain click gives the type's default size.
    ``size`` = (width, height) forces that size whatever the shape drawn (0 keeps a dimension
    as drawn, or the type's own after a click); it does not apply to checkboxes and radios.
    Checkboxes stay square, a radio group is as tall as its buttons."""
    r = pymupdf.Rect(rect)
    r.normalize()
    default_w, default_h = KINDS[kind][2]
    if size and kind not in SQUARE + (RADIO,):
        drawn = r.width >= MIN_SIZE or r.height >= MIN_SIZE
        w = size[0] or (r.width if drawn else default_w)
        h = size[1] or (r.height if drawn else default_h)
        return shift_inside(pymupdf.Rect(r.x0, r.y0, r.x0 + max(w, MIN_SIZE), r.y0 + max(h, MIN_SIZE)),
                            page_rect)
    if kind == RADIO:
        height = RADIO_SIDE + RADIO_STEP * (max(n_options, 1) - 1)
        r = pymupdf.Rect(r.x0, r.y0, r.x0 + RADIO_SIDE, r.y0 + height)
    elif r.width < MIN_SIZE and r.height < MIN_SIZE:  # click: default size at that point
        r = pymupdf.Rect(r.x0, r.y0, r.x0 + default_w, r.y0 + default_h)
    else:
        r = pymupdf.Rect(r.x0, r.y0, r.x0 + max(r.width, MIN_SIZE), r.y0 + max(r.height, MIN_SIZE))
        if kind in SQUARE:
            side = max(r.width, r.height)
            r = pymupdf.Rect(r.x0, r.y0, r.x0 + side, r.y0 + side)
    return shift_inside(r, page_rect)


def shift_inside(rect: pymupdf.Rect, page_rect: pymupdf.Rect) -> pymupdf.Rect:
    """``rect`` slid back inside the page (never shrunk, unless larger than the page)."""
    dx = min(0, page_rect.x1 - rect.x1) or max(0, page_rect.x0 - rect.x0)
    dy = min(0, page_rect.y1 - rect.y1) or max(0, page_rect.y0 - rect.y0)
    return pymupdf.Rect(rect.x0 + dx, rect.y0 + dy, rect.x1 + dx, rect.y1 + dy) & page_rect


def clamp_move(rect, dx: float, dy: float, page_rect: pymupdf.Rect) -> tuple[float, float]:
    """The part of a move (dx, dy) that keeps ``rect`` inside the page."""
    moved = shift_inside(pymupdf.Rect(rect) + (dx, dy, dx, dy), page_rect)
    return moved.x0 - rect[0], moved.y0 - rect[1]


# ---- creation --------------------------------------------------------------------------
def _pdf_name(text: str, taken: set[str]) -> str:
    base = slug(text) or "choix"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


def _apply_look(widget: pymupdf.Widget, style: dict) -> None:
    """Colours and border of a widget (the text settings are applied only to text fields)."""
    widget.fill_color = style["fill"]
    widget.border_color = style["border"]
    widget.border_width = style["border_width"] if style["border"] else 0
    widget.text_color = style["color"]


def _create_radio_group(page: pymupdf.Page, spec: dict) -> int:
    doc = page.parent
    options = spec.get("options") or list(DEFAULT_OPTIONS)
    x0, y0 = spec["rect"][0], spec["rect"][1]
    style = make_style(**(spec.get("style") or {}))
    kids = []
    for i in range(len(options)):
        w = pymupdf.Widget()
        w.field_name = f"_radio_{i}"
        w.field_type = pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON
        w.rect = pymupdf.Rect(x0, y0 + i * RADIO_STEP, x0 + RADIO_SIDE, y0 + i * RADIO_STEP + RADIO_SIDE)
        w.field_value = "Off"
        _apply_look(w, style)
        kids.append(page.add_widget(w).xref)
    flags = _RADIO_FLAGS | (forms.FLAG_REQUIRED if spec.get("required") else 0) \
        | (forms.FLAG_READONLY if spec.get("readonly") else 0)
    parent = doc.get_new_xref()
    doc.update_object(parent, "<<>>")
    doc.xref_set_key(parent, "FT", "/Btn")
    doc.xref_set_key(parent, "Ff", str(flags))
    doc.xref_set_key(parent, "T", pymupdf.get_pdf_str(spec["name"]))
    if spec.get("label"):
        doc.xref_set_key(parent, "TU", pymupdf.get_pdf_str(spec["label"]))
    doc.xref_set_key(parent, "V", "/Off")
    doc.xref_set_key(parent, "Kids", "[" + " ".join(f"{k} 0 R" for k in kids) + "]")
    taken: set[str] = {"off"}
    for kid, option in zip(kids, options):
        export = _pdf_name(option, taken)
        doc.xref_set_key(kid, "Parent", f"{parent} 0 R")
        for key in ("T", "FT", "Ff", "V"):
            doc.xref_set_key(kid, key, "null")
        doc.xref_set_key(kid, "TU", pymupdf.get_pdf_str(option))
        doc.xref_set_key(kid, "AS", "/Off")
        for path in ("AP/N", "AP/D"):
            kind, value = doc.xref_get_key(kid, path)
            if kind == "dict":
                doc.xref_set_key(kid, path, value.replace("/Yes", "/" + export))
    catalog = doc.pdf_catalog()
    fields = doc.xref_get_key(catalog, "AcroForm/Fields")[1]
    refs = [r for r in re.findall(r"(\d+) 0 R", fields) if int(r) not in kids]
    doc.xref_set_key(catalog, "AcroForm/Fields",
                     "[" + " ".join(f"{r} 0 R" for r in refs + [str(parent)]) + "]")
    return kids[0]


def create_field(page: pymupdf.Page, spec: dict) -> int:
    """Add the field described by ``spec`` to ``page`` and return its (first) xref."""
    kind = spec["kind"]
    if kind == RADIO:
        return _create_radio_group(page, spec)
    widget = pymupdf.Widget()
    widget.field_name = spec["name"]
    widget.field_type = KINDS[kind][1]
    widget.rect = pymupdf.Rect(spec["rect"])
    flags = 0
    if spec.get("required"):
        flags |= forms.FLAG_REQUIRED
    if spec.get("readonly"):
        flags |= forms.FLAG_READONLY
    if kind == MULTILINE:
        flags |= forms.FLAG_MULTILINE
    if kind == PASSWORD:
        flags |= forms.FLAG_PASSWORD
    widget.field_flags = flags
    widget.field_label = spec.get("label") or ""
    style = make_style(**(spec.get("style") or {}))
    _apply_look(widget, style)
    if kind == NUMBER:
        widget.script_format = _NUMBER_FORMAT
    elif kind == DATE:
        widget.script_format = _DATE_FORMAT
    if kind == CHECKBOX:
        widget.field_value = "Off"
    else:
        widget.text_font = style["font"]
        widget.text_fontsize = style["fontsize"]
    if kind in CHOICES:
        widget.choice_values = list(spec.get("options") or DEFAULT_OPTIONS)
    added = page.add_widget(widget)
    if kind in TEXTUAL and style["align"]:
        page.parent.xref_set_key(added.xref, "Q", str(style["align"]))
    return added.xref


def delete_field(page: pymupdf.Page, xref: int) -> dict:
    """Delete the field (the whole radio group) holding ``xref``; return its spec."""
    widget = find(page, xref)
    if widget is None:
        raise LookupError("Champ introuvable")
    spec = spec_of(page, widget)
    for member in group_of(page, widget):
        page.delete_widget(member)
    return spec


def move_field(page: pymupdf.Page, xref: int, dx: float, dy: float) -> None:
    widget = find(page, xref)
    if widget is None:
        raise LookupError("Champ introuvable")
    for member in group_of(page, widget):
        member.rect = pymupdf.Rect(member.rect) + (dx, dy, dx, dy)
        member.update()


# ---- commands ---------------------------------------------------------------------------
class _Snapshot(Command):
    """A change that creates or deletes PDF objects. Recreating a field gives it a new xref,
    which would break later commands of the history that still point at the old one, so
    undo and redo restore the whole document as it was before / after instead."""

    def __init__(self):
        self.before: bytes | None = None
        self.after: bytes | None = None
        self._names: list | None = None

    def _apply(self, document: PdfDocument) -> None:
        raise NotImplementedError

    def do(self, document: PdfDocument) -> None:
        if self.after is not None:  # redo
            document._replace(self.after)
            document.names = list(self._names)
            return
        self.before = document.doc.tobytes()
        self._names = list(document.names)
        self._apply(document)
        self.after = document.doc.tobytes()

    def undo(self, document: PdfDocument) -> None:
        document._replace(self.before)
        document.names = list(self._names)


class AddField(_Snapshot):
    label = "Ajouter un champ"

    def __init__(self, index: int, spec: dict):
        super().__init__()
        self.index, self.spec = index, spec
        self.xref: int | None = None

    def _apply(self, document: PdfDocument) -> None:
        self.xref = create_field(document.doc[self.index], self.spec)
        document.touch(self.index)


class DeleteField(_Snapshot):
    label = "Supprimer le champ"

    def __init__(self, index: int, xref: int):
        super().__init__()
        self.index, self.xref = index, xref
        self.spec: dict | None = None

    def _apply(self, document: PdfDocument) -> None:
        self.spec = delete_field(document.doc[self.index], self.xref)
        document.touch(self.index)


class MoveField(Command):
    label = "Déplacer le champ"

    def __init__(self, index: int, xref: int, dx: float, dy: float):
        self.index, self.xref, self.dx, self.dy = index, xref, dx, dy

    def do(self, document: PdfDocument) -> None:
        move_field(document.doc[self.index], self.xref, self.dx, self.dy)
        document.touch(self.index)

    def undo(self, document: PdfDocument) -> None:
        move_field(document.doc[self.index], self.xref, -self.dx, -self.dy)
        document.touch(self.index)


class EditField(_Snapshot):
    """Replace a field by another spec (label, name, type, options…), in place."""

    label = "Modifier le champ"

    def __init__(self, index: int, xref: int, spec: dict):
        super().__init__()
        self.index, self.xref, self.new = index, xref, spec

    def _apply(self, document: PdfDocument) -> None:
        page = document.doc[self.index]
        delete_field(page, self.xref)
        self.xref = create_field(page, self.new)
        document.touch(self.index)

# SPDX-License-Identifier: AGPL-3.0-or-later
"""Form-field behaviour that PDF viewers are expected to provide (GTK-free).

PyMuPDF exposes fields and their JavaScript actions as strings but does not run
them: the few Acrobat helpers that matter in practice (date/number formats,
simple calculations) are interpreted here.
"""

from __future__ import annotations

import ast
import datetime as dt
import math
import operator
import re

import pymupdf

FLAG_READONLY = 1
FLAG_REQUIRED = 1 << 1
FLAG_PASSWORD = 1 << 13
FLAG_MULTILINE = 1 << 12
FLAG_COMBO_EDIT = 1 << 18
FLAG_COMB = 1 << 24

TOGGLES = (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON)
CHOICES = (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX)


def is_readonly(widget: pymupdf.Widget) -> bool:
    return bool(widget.field_flags & FLAG_READONLY)


def is_required(widget: pymupdf.Widget) -> bool:
    return bool(widget.field_flags & FLAG_REQUIRED)


def is_filled(widget: pymupdf.Widget, group_filled: bool = False) -> bool:
    """Whether a field holds a value (a radio group counts as filled once one button is on)."""
    if widget.field_type == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
        return group_filled
    return widget.field_value not in ("", None, "Off", False, [])


def overflows(widget: pymupdf.Widget) -> bool:
    """A single-line text value wider than its field (the page shows it clipped)."""
    if (widget.field_type != pymupdf.PDF_WIDGET_TYPE_TEXT or is_password(widget)
            or widget.field_flags & FLAG_MULTILINE or not widget.field_value):
        return False
    size = widget.text_fontsize or widget.rect.height * 0.7
    return pymupdf.get_text_length(str(widget.field_value), "helv", size) > widget.rect.width - 4


def fill_color(widget: pymupdf.Widget) -> tuple[float, float, float]:
    """The field's background colour (white when it has none)."""
    color = widget.fill_color
    return tuple(color) if color and len(color) == 3 else (1.0, 1.0, 1.0)


def draws_text(widget: pymupdf.Widget) -> bool:
    """Fields whose value the viewer paints itself (crisp, like the rest of the interface)."""
    return bool(widget.field_value and not is_password(widget) and not comb_cells(widget)
                and widget.field_type in (pymupdf.PDF_WIDGET_TYPE_TEXT, *CHOICES))


def alignment(doc: pymupdf.Document, widget: pymupdf.Widget) -> int:
    """0 left, 1 centre, 2 right (the field's /Q, possibly inherited from its parent)."""
    kind, value = doc.xref_get_key(widget.xref, "Q")
    if kind == "null":
        parent = doc.xref_get_key(widget.xref, "Parent")[1].split()
        if parent and parent[0].isdigit():
            kind, value = doc.xref_get_key(int(parent[0]), "Q")
    return int(value) if kind == "int" else 0


def is_password(widget: pymupdf.Widget) -> bool:
    return bool(widget.field_flags & FLAG_PASSWORD)


def comb_cells(widget: pymupdf.Widget) -> int:
    """Number of cells of a comb field (0 when it is not one)."""
    if widget.field_type == pymupdf.PDF_WIDGET_TYPE_TEXT and widget.field_flags & FLAG_COMB:
        return max(widget.text_maxlen or 0, 0)
    return 0


def is_editable_choice(widget: pymupdf.Widget) -> bool:
    return bool(widget.field_flags & FLAG_COMBO_EDIT)


def choice_options(widget: pymupdf.Widget) -> list[str]:
    return [c if isinstance(c, str) else c[0] for c in (widget.choice_values or [])]


# ---- text kinds and formats -------------------------------------------------
def text_kind(widget: pymupdf.Widget) -> str:
    """'date', 'number', 'percent' or 'text', from the field's format action."""
    script = widget.script_format or ""
    if "AFDate" in script or widget.text_format == pymupdf.PDF_WIDGET_TX_FORMAT_DATE:
        return "date"
    if "AFPercent" in script:
        return "percent"
    if "AFNumber" in script or widget.text_format == pymupdf.PDF_WIDGET_TX_FORMAT_NUMBER:
        return "number"
    return "text"


_DATE_TOKENS = (("yyyy", "%Y"), ("yy", "%y"), ("mmmm", "%B"), ("mmm", "%b"),
                ("mm", "%m"), ("m", "%-m"), ("dddd", "%A"), ("ddd", "%a"),
                ("dd", "%d"), ("d", "%-d"))


def date_format(widget: pymupdf.Widget) -> str:
    """strptime/strftime pattern of a date field (Acrobat ``dd/mm/yyyy`` style)."""
    found = re.search(r'AFDate_Format(?:Ex)?\(\s*["\']([^"\']+)["\']', widget.script_format or "")
    spec = found.group(1) if found else "dd/mm/yyyy"
    return re.sub("|".join(t for t, _ in _DATE_TOKENS),
                  lambda m: dict(_DATE_TOKENS)[m.group(0)], spec)


def parse_date(text: str, pattern: str) -> dt.date | None:
    text = text.strip()
    for candidate in (pattern, pattern.replace("%-d", "%d").replace("%-m", "%m")):
        try:
            return dt.datetime.strptime(text, candidate).date()
        except ValueError:
            continue
    return None


def _format_args(widget: pymupdf.Widget) -> list[int]:
    found = re.search(r"AF(?:Number|Percent)_Format\(([^)]*)\)", widget.script_format or "")
    if not found:
        return []
    return [int(n) for n in re.findall(r"-?\d+", found.group(1).split('"')[0])]


def decimals(widget: pymupdf.Widget) -> int | None:
    args = _format_args(widget)
    return args[0] if args else None


def comma_decimal(widget: pymupdf.Widget) -> bool:
    args = _format_args(widget)
    return len(args) > 1 and args[1] in (2, 3)


def to_number(text) -> float:
    try:
        return float(str(text).strip().rstrip("%").replace(" ", "").replace(",", "."))
    except ValueError:
        return 0.0


def format_number(value: float, ndec: int | None, comma: bool) -> str:
    text = f"{value:.{ndec}f}" if ndec is not None else f"{round(value, 10):g}"
    return text.replace(".", ",") if comma else text


def normalize_text(widget: pymupdf.Widget, text: str) -> str:
    """The stored value for what the user typed (number rounding, date layout)."""
    text = text.strip()
    kind = text_kind(widget)
    if kind == "percent":
        text = text.rstrip("% ")
    if not text or kind == "text":
        return text
    if kind == "date":
        day = parse_date(text, date_format(widget))
        if day is None:
            raise ValueError("Date invalide")
        return day.strftime(date_format(widget))
    if not re.fullmatch(r"-?\d*[.,]?\d*", text) or text in ("-", ".", ",", "-.", "-,"):
        raise ValueError("Nombre invalide")
    number = format_number(to_number(text), decimals(widget), comma_decimal(widget))
    return number + "%" if kind == "percent" else number


# ---- calculation scripts ---------------------------------------------------------
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv}
_GETFIELD = (r'(?:Number|parseFloat|parseInt)?\(?\s*this\.getField\(\s*["\']([^"\']+)["\']\s*\)'
             r'\.value\s*\)?')


def _arith(node) -> float:
    if isinstance(node, ast.Expression):
        return _arith(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        right = _arith(node.right)
        if isinstance(node.op, ast.Div) and right == 0:
            return 0.0
        return _OPS[type(node.op)](_arith(node.left), right)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _arith(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    raise ValueError("expression non prise en charge")


def evaluate_calc(script: str, value_of) -> float | None:
    """Run a calculation action. ``value_of(name)`` gives a field's number.

    Understands ``AFSimple_Calculate("SUM", new Array("a", "b"))`` and
    ``event.value = <arithmetic on this.getField("x").value>``; anything else
    returns None (the field is left untouched).
    """
    simple = re.search(r'AFSimple_Calculate\(\s*["\'](\w+)["\']\s*,\s*(?:new\s+Array)?\(?\s*\[?([^\])]*)', script)
    if simple:
        names = re.findall(r'["\']([^"\']+)["\']', simple.group(2))
        numbers = [value_of(n) for n in names]
        func = simple.group(1).upper()
        if not numbers:
            return 0.0
        return {"SUM": sum, "AVG": lambda v: sum(v) / len(v), "MIN": min, "MAX": max,
                "PRD": math.prod}.get(func, lambda v: None)(numbers)
    assign = re.search(r"event\.value\s*=\s*([^;]+);?", script)
    if not assign:
        return None
    expr = re.sub(_GETFIELD, lambda m: repr(value_of(m.group(1))), assign.group(1)).strip()
    if not re.fullmatch(r"[\d\s+\-*/().eE]+", expr):
        return None
    try:
        return _arith(ast.parse(expr, mode="eval"))
    except (ValueError, SyntaxError):
        return None


def _all_widgets(doc: pymupdf.Document):
    for page in doc:
        yield from ((page.number, w) for w in page.widgets())


def recalculate(doc: pymupdf.Document) -> set[int]:
    """Refresh every calculated field; returns the indices of pages that changed."""
    if not doc.is_form_pdf:
        return set()
    changed: set[int] = set()
    for _ in range(2):  # a calculated field may feed another one
        values = {}
        calcs = []
        for index, w in _all_widgets(doc):
            values.setdefault(w.field_name, w.field_value)
            if w.script_calc:
                calcs.append((index, w.xref, w.script_calc))
        moved = False
        for index, xref, script in calcs:
            # widgets are only valid while their page is current: fetch it again
            page = doc[index]  # keep a reference: a widget dies with its page object
            w = next(x for x in page.widgets() if x.xref == xref)
            result = evaluate_calc(script, lambda n: to_number(values.get(n, "")))
            if result is None:
                continue
            text = format_number(result, decimals(w), comma_decimal(w))
            if text != (w.field_value or ""):
                set_value(w, text)
                values[w.field_name] = text
                changed.add(index)
                moved = True
        if not moved:
            break
    return changed


def set_value(widget: pymupdf.Widget, value) -> None:
    """Write a field value. PyMuPDF silently ignores "" so an empty value is written by hand."""
    if value not in ("", None):
        widget.field_value = value
        widget.update()
        return
    doc = widget.parent.parent
    widget.field_value = " "  # draws an empty-looking appearance
    widget.update()
    holder = widget.xref
    if doc.xref_get_key(holder, "V")[0] == "null":
        parent = doc.xref_get_key(holder, "Parent")[1].split()
        if parent and parent[0].isdigit():
            holder = int(parent[0])
    doc.xref_set_key(holder, "V", "()")


# ---- same-name fields --------------------------------------------------------------
def propagate(doc: pymupdf.Document, source_xref: int, name: str, value) -> set[int]:
    """Copy a value onto the other widgets of the same field; returns the pages touched."""
    touched: set[int] = set()
    for index, w in _all_widgets(doc):
        if w.field_name == name and w.xref != source_xref and w.field_type not in TOGGLES:
            if (w.field_value or "") != (value or ""):
                set_value(w, value)
            touched.add(index)
    return touched


# ---- appearance ----------------------------------------------------------------------
def normalize_radio_appearances(doc: pymupdf.Document) -> None:
    """Redraw radio buttons with PyMuPDF's own appearance.

    Producers often ship an off-centre circle that renders as two overlapping rings
    until the first click regenerates it. Selection state is left as found.
    """
    if not doc.is_form_pdf:
        return
    for page in doc:
        groups: dict[str, list[pymupdf.Widget]] = {}
        for w in page.widgets():
            if w.field_type == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
                groups.setdefault(w.field_name, []).append(w)
        for widgets in groups.values():
            selected = [w for w in widgets if w.field_value not in ("Off", "", None, False)]
            target = selected[0] if selected else widgets[0]
            target.field_value = target.on_state()
            target.update()
            if not selected:
                doc.xref_set_key(target.xref, "AS", "/Off")
                parent = doc.xref_get_key(target.xref, "Parent")[1].split()
                if parent and parent[0].isdigit():
                    doc.xref_set_key(int(parent[0]), "V", "/Off")


# ---- push buttons --------------------------------------------------------------------
def button_action(doc: pymupdf.Document, widget: pymupdf.Widget) -> tuple[str, str] | None:
    """What a push button does: ("reset" | "print" | "alert" | "submit", argument) or None.

    Only these few well-known actions are understood; nothing is ever executed or sent.
    """
    action = doc.xref_get_key(widget.xref, "A")[1]
    kind = re.search(r"/S\s*/(\w+)", action)
    kind = kind.group(1) if kind else ""
    script = widget.script or ""
    if kind == "ResetForm" or "resetForm" in script:
        return "reset", ""
    if kind == "SubmitForm":
        found = re.search(r"/F\s*\((.*?)\)", action)
        return "submit", found.group(1) if found else ""
    if re.search(r"\bprint\s*\(", script):
        return "print", ""
    alert = re.search(r'app\.alert\(\s*(["\'])(.*?)\1', script)
    if alert:
        return "alert", alert.group(2)
    return None


def default_value(doc: pymupdf.Document, widget: pymupdf.Widget) -> str:
    """The field's /DV (inherited from its parent), "" when it has none."""
    xref = widget.xref
    for _ in range(2):
        kind, value = doc.xref_get_key(xref, "DV")
        if kind in ("string", "name"):
            return value.lstrip("/") if kind == "name" else value
        parent = doc.xref_get_key(xref, "Parent")[1].split()
        if not (parent and parent[0].isdigit()):
            break
        xref = int(parent[0])
    return ""


def clear_radio_group(doc: pymupdf.Document, xref: int) -> None:
    """Unselect a radio group. PyMuPDF refuses to when the field forbids toggling off."""
    parent = doc.xref_get_key(xref, "Parent")[1].split()
    if not (parent and parent[0].isdigit()):
        doc.xref_set_key(xref, "AS", "/Off")
        return
    group = int(parent[0])
    kids = re.findall(r"(\d+) 0 R", doc.xref_get_key(group, "Kids")[1])
    for kid in kids:
        doc.xref_set_key(int(kid), "AS", "/Off")
    doc.xref_set_key(group, "V", "/Off")

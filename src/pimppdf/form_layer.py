# SPDX-License-Identifier: AGPL-3.0-or-later
"""View-only layer over form fields.

Draws the hints a static page cannot give: greyed read-only fields, comb cells,
a red asterisk on empty required fields, and a horizontal scrollbar on single-line
fields whose text is wider than the box (the page image itself is clipped).
"""

from __future__ import annotations

from dataclasses import dataclass

import pymupdf
from gi.repository import Gdk, Graphene, Pango

from . import form_builder, forms

PAD = 3.5          # text inset inside a field, in page points
BAR = 7.0          # scrollbar height, in px


def _rgba(r, g, b, a=1.0) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.red, c.green, c.blue, c.alpha = r, g, b, a
    return c


READONLY_TINT = _rgba(0.45, 0.45, 0.45, 0.22)
REQUIRED_RED = _rgba(0.86, 0.1, 0.1)
COMB_LINE = _rgba(0, 0, 0, 0.4)
FAMILIES = {"Helv": "Helvetica, Liberation Sans, Arial, sans-serif",
            "TiRo": "Times New Roman, Liberation Serif, Times, serif",
            "Cour": "Courier New, Liberation Mono, Courier, monospace"}
LABEL_COLOR = _rgba(0.2, 0.3, 0.5, 0.55)
BAR_TRACK = _rgba(0, 0, 0, 0.08)
BAR_THUMB = _rgba(0, 0, 0, 0.38)


@dataclass
class Info:
    xref: int
    rect: tuple
    readonly: bool
    cells: int
    missing: bool
    scrolls: bool
    text: str
    size: float
    fill: tuple
    color: tuple
    draw: bool = False          # the value is painted here rather than by the page image
    align: int = 0
    bordered: bool = True
    multiline: bool = False
    star: tuple | None = None   # where the required asterisk goes (a radio group gets one)
    label: str = ""             # the field's label (/TU), shown by the "labels" display option
    name: str = ""
    option: str = ""            # radio button: its own text
    radio: bool = False
    font: str = "Helv"


def _caption(label: str, name: str) -> str:
    """Watermark text: the label and the technical name, to read both at a glance."""
    return f"{label} · {name}" if label and label != name else (label or name)


class FormLayer:
    def __init__(self, view):
        self.view = view
        self._cache: dict[int, tuple[tuple, list[Info]]] = {}
        self.offsets: dict[int, float] = {}   # field xref -> horizontal scroll, in page points
        self._text_width: dict[int, float] = {}  # field xref -> laid-out text width, in px

    # ---- data ---------------------------------------------------------------------
    def fields(self, index: int) -> list[Info]:
        document = self.view.document
        key = document.page_key(index)
        cached = self._cache.get(index)
        if cached and cached[0] == key:
            return cached[1]
        page = document.doc[index]
        widgets = [w for w in page.widgets() if w.field_type != pymupdf.PDF_WIDGET_TYPE_BUTTON]
        radio_on = {w.field_name for w in widgets
                    if w.field_type == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON
                    and w.field_value not in ("Off", "", None)}
        infos = []
        for w in widgets:
            # a checkbox may legitimately stay empty, whatever the file says
            required = (forms.is_required(w) and w.field_type != pymupdf.PDF_WIDGET_TYPE_CHECKBOX
                        and not forms.is_filled(w, w.field_name in radio_on))
            info = Info(
                w.xref, tuple(w.rect), forms.is_readonly(w), forms.comb_cells(w), required,
                forms.overflows(w), str(w.field_value or ""),
                w.text_fontsize or w.rect.height * 0.7, forms.fill_color(w),
                tuple(w.text_color) if w.text_color and len(w.text_color) == 3 else (0.1, 0.1, 0.1))
            # a field without background shows the page's own rendering of its value
            info.draw = forms.draws_text(w) and bool(w.fill_color)
            info.font = w.text_font or "Helv"
            info.align = forms.alignment(document.doc, w)
            info.bordered = bool(w.border_color)
            info.multiline = bool(w.field_flags & forms.FLAG_MULTILINE)
            info.star = tuple(w.rect) if required else None
            info.label = form_builder.field_label(document.doc, w)
            info.name = w.field_name
            if w.field_type == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
                info.radio = True
                info.option = form_builder.option_text(document.doc, w)
            infos.append(info)
        # one asterisk per radio group, after the group
        groups: dict[str, list[tuple[Info, pymupdf.Widget]]] = {}
        for info, w in zip(infos, widgets):
            if w.field_type == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON:
                groups.setdefault(w.field_name, []).append((info, w))
        for members in groups.values():
            union = pymupdf.Rect(members[0][0].rect)
            for info, _w in members[1:]:
                union |= pymupdf.Rect(info.rect)
            # the labels sit right of the buttons: put the asterisk after the last of them
            words = page.get_text("words", clip=pymupdf.Rect(union.x1, union.y0, union.x1 + 80, union.y1))
            union.x1 = max([union.x1] + [word[2] for word in words])
            for n, (info, _w) in enumerate(members):
                info.star = tuple(union) if n == 0 and info.missing else None
        self._cache[index] = (key, infos)
        return infos

    def scrollable_at(self, index: int, point) -> Info | None:
        for info in self.fields(index):
            if info.scrolls and pymupdf.Rect(info.rect[0], info.rect[1], info.rect[2],
                                             info.rect[3] + 10).contains(point):
                return info
        return None

    # ---- scrolling ------------------------------------------------------------------
    def _max_offset(self, info: Info, scale: float) -> float:
        inner = (info.rect[2] - info.rect[0] - 2 * PAD) * scale
        return max(self._text_width.get(info.xref, 0.0) - inner, 0.0) / scale

    def scroll_by(self, page_widget, info: Info, delta_pt: float) -> None:
        self.set_offset(page_widget, info, self.offsets.get(info.xref, 0.0) + delta_pt)

    def set_offset(self, page_widget, info: Info, offset_pt: float) -> None:
        offset_pt = min(max(offset_pt, 0.0), self._max_offset(info, page_widget.scale))
        if offset_pt != self.offsets.get(info.xref, 0.0):
            self.offsets[info.xref] = offset_pt
            page_widget.queue_draw()

    def in_bar_zone(self, page_widget, info: Info, y_px: float) -> bool:
        box = page_widget.to_widget(info.rect)
        return y_px >= box.get_y() + box.get_height() - 6

    def drag_to(self, page_widget, info: Info, x_px: float) -> None:
        """Move the scrollbar thumb so its centre follows the pointer."""
        box = page_widget.to_widget(info.rect)
        scale = page_widget.scale
        inner = box.get_width() - 2 * PAD * scale
        total = self._text_width.get(info.xref, inner)
        thumb = max(box.get_width() * inner / total, 20.0)
        free = max(box.get_width() - thumb, 1.0)
        ratio = min(max((x_px - box.get_x() - thumb / 2) / free, 0.0), 1.0)
        self.set_offset(page_widget, info, ratio * self._max_offset(info, scale))

    # ---- drawing --------------------------------------------------------------------
    def snapshot_page(self, page_widget, snapshot) -> None:
        document = self.view.document
        if document is None or not document.doc.is_form_pdf:
            return
        infos = self.fields(page_widget.index)
        if getattr(self.view, "show_field_labels", False):
            self._labels(page_widget, snapshot, infos)
        for info in infos:
            box = page_widget.to_widget(info.rect)
            if info.draw:
                self._field_text(page_widget, snapshot, box, info)
            if info.readonly:
                snapshot.append_color(READONLY_TINT, box)
            for n in range(1, info.cells):
                x = box.get_x() + box.get_width() * n / info.cells
                snapshot.append_color(COMB_LINE, Graphene.Rect().init(x - 0.5, box.get_y(), 1, box.get_height()))
            if info.missing and info.star:
                self._asterisk(page_widget, snapshot, page_widget.to_widget(info.star))

    def _labels(self, page_widget, snapshot, infos: list[Info]) -> None:
        """Watermark labels, outside the fields: under each one, flush right. A radio button
        shows its own text on its right; the group's label goes under the group.
        Painted on the view only, so never part of the saved PDF."""
        scale = page_widget.scale
        groups: dict[str, list[Info]] = {}
        for info in infos:
            if info.radio:
                groups.setdefault(info.name, []).append(info)
                self._tag(page_widget, snapshot, page_widget.to_widget(info.rect), info.option, scale,
                          beside=True)
            else:
                self._tag(page_widget, snapshot, page_widget.to_widget(info.rect),
                          _caption(info.label, info.name), scale)
        for members in groups.values():
            union = pymupdf.Rect(members[0].rect)
            for info in members[1:]:
                union |= pymupdf.Rect(info.rect)
            self._tag(page_widget, snapshot, page_widget.to_widget(tuple(union)),
                      _caption(members[0].label, members[0].name), scale)

    @staticmethod
    def _tag(page_widget, snapshot, box, text: str, scale: float, beside: bool = False) -> None:
        if not text:
            return
        layout = page_widget.create_pango_layout(text)
        font = Pango.FontDescription.from_string("Sans")
        font.set_absolute_size(min(max(8.0 * scale, 8.0), 16.0) * Pango.SCALE)
        layout.set_font_description(font)
        width, height = layout.get_pixel_size()
        if beside:
            x, y = box.get_x() + box.get_width() + 4, box.get_y() + (box.get_height() - height) / 2
        else:
            x, y = box.get_x() + box.get_width() - width, box.get_y() + box.get_height() + 1
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x, y))
        snapshot.append_layout(layout, LABEL_COLOR)
        snapshot.restore()

    def _field_text(self, page_widget, snapshot, box, info: Info) -> None:
        """Paint a field's value with Pango (as sharp as the interface), over the page image.

        Long single-line values are shifted by the scroll offset and get a scrollbar.
        """
        scale = page_widget.scale
        inset = 3.0 if info.bordered else 0.0  # keep the field's own border (drawn with a bevel)
        inner = Graphene.Rect().init(box.get_x() + inset, box.get_y() + inset,
                                     box.get_width() - 2 * inset, box.get_height() - 2 * inset)
        snapshot.push_clip(inner)
        snapshot.append_color(_rgba(*info.fill), inner)
        layout = page_widget.create_pango_layout(info.text)
        font = Pango.FontDescription.from_string(FAMILIES.get(info.font, FAMILIES["Helv"]))
        font.set_absolute_size(info.size * scale * Pango.SCALE)
        layout.set_font_description(font)
        text_w = box.get_width() - 2 * PAD * scale
        if info.multiline:
            layout.set_width(int(text_w * Pango.SCALE))
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
            layout.set_line_spacing(1.2)
        width, height = layout.get_pixel_size()
        x = box.get_x() + PAD * scale
        if info.scrolls:
            self._text_width[info.xref] = width + 2 * PAD * scale
            x -= min(self.offsets.get(info.xref, 0.0), self._max_offset(info, scale)) * scale
            y = box.get_y() + (box.get_height() - height) / 2
        elif info.multiline:
            y = box.get_y() + PAD * scale
        else:
            y = box.get_y() + (box.get_height() - height) / 2
            x += {1: (text_w - width) / 2, 2: text_w - width}.get(info.align, 0)
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x, y))
        snapshot.append_layout(layout, _rgba(*info.color))
        snapshot.restore()
        snapshot.pop()
        if info.scrolls:  # outside the field, in the gap below it, so it never hides the text
            self._scrollbar(snapshot, box, info, scale)

    def _scrollbar(self, snapshot, box, info: Info, scale: float) -> None:
        track_w = box.get_width()
        total = self._text_width[info.xref]
        inner_w = box.get_width() - 2 * PAD * scale
        if total <= inner_w:
            return
        offset = min(self.offsets.get(info.xref, 0.0), self._max_offset(info, scale))
        y = box.get_y() + box.get_height() + 2
        snapshot.append_color(BAR_TRACK, Graphene.Rect().init(box.get_x(), y, track_w, BAR))
        thumb = max(track_w * inner_w / total, 20.0)
        max_off = self._max_offset(info, scale) * scale
        x = box.get_x() + (offset * scale / max_off if max_off else 0) * (track_w - thumb)
        snapshot.append_color(BAR_THUMB, Graphene.Rect().init(x, y, thumb, BAR))

    @staticmethod
    def _asterisk(page_widget, snapshot, box) -> None:
        """A red * just after an empty required field (like CSS ``content-after``)."""
        layout = page_widget.create_pango_layout("*")
        font = Pango.FontDescription()
        font.set_weight(Pango.Weight.BOLD)
        font.set_absolute_size(min(max(box.get_height() * 0.9, 9), 18) * Pango.SCALE)
        layout.set_font_description(font)
        _width, height = layout.get_pixel_size()
        snapshot.save()
        snapshot.translate(Graphene.Point().init(box.get_x() + box.get_width() + 4, box.get_y() + (box.get_height() - height) / 2))
        snapshot.append_layout(layout, REQUIRED_RED)
        snapshot.restore()

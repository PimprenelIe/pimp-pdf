# SPDX-License-Identifier: AGPL-3.0-or-later
"""SVG layer drawn over the pages, on screen only (never written to the PDF).

Typical use: check a print layout or a die-cut drawn in Inkscape against the
PDF. Multi-page Inkscape documents (``inkscape:page`` in the named view) are
split into pages and mapped onto the PDF pages.
"""

from __future__ import annotations

import dataclasses
import os
import re
import xml.etree.ElementTree as ET
from collections import OrderedDict
from dataclasses import dataclass, field

import pymupdf
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk

INKSCAPE = "{http://www.inkscape.org/namespaces/inkscape}"
SODIPODI = "{http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd}"
SVG = "{http://www.w3.org/2000/svg}"

OFFSET, MANUAL, SINGLE = "offset", "manual", "single"


# ---- pure logic (tested without GTK) ------------------------------------------
def _number(value: str | None) -> float | None:
    if value is None:
        return None
    m = re.match(r"\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)", value)
    return float(m.group(1)) if m else None


ROOT_RE = re.compile(rb"<svg\b[^>]*>", re.S)
SIZE_ATTR_RE = re.compile(rb"\s(?:width|height|viewBox)\s*=\s*(\"[^\"]*\"|'[^']*')")


def _unit(value: str | None) -> str:
    m = re.match(r"\s*[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?\s*([a-z%]*)", value or "")
    return m.group(1) if m else ""


def _with_view(data: bytes, x: float, y: float, w: float, h: float, unit_scale: float,
               unit: str) -> bytes:
    """The same SVG, its root showing only the (x, y, w, h) user-unit area."""
    m = ROOT_RE.search(data)
    tag = SIZE_ATTR_RE.sub(b"", m.group(0))
    attrs = (f' width="{w * unit_scale:g}{unit}" height="{h * unit_scale:g}{unit}"'
             f' viewBox="{x:g} {y:g} {w:g} {h:g}"').encode()
    tag = tag[:4] + attrs + tag[4:]
    return data[:m.start()] + tag + data[m.end():]


def svg_pages(data: bytes) -> list[pymupdf.Document]:
    """One single-page MuPDF document per SVG page (sizes in points).

    Inkscape 1.2+ multi-page documents list their pages as ``inkscape:page``
    elements (in user units, possibly outside the root viewBox); otherwise the
    whole drawing is one page.
    """
    whole = pymupdf.open(stream=data, filetype="svg")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return [whole]
    named = root.find(f"{SODIPODI}namedview")
    pages = named.findall(f"{INKSCAPE}page") if named is not None else []
    if not pages or not ROOT_RE.search(data):
        return [whole]
    view_box = [_number(v) for v in re.split(r"[\s,]+", root.get("viewBox", "").strip()) if v]
    width = _number(root.get("width"))
    unit = _unit(root.get("width"))
    if len(view_box) == 4 and view_box[2]:
        unit_scale = (width / view_box[2]) if width else 1.0
    else:
        unit_scale = 1.0
    out = []
    for page in pages:
        x, y = _number(page.get("x")) or 0.0, _number(page.get("y")) or 0.0
        w, h = _number(page.get("width")), _number(page.get("height"))
        if w and h:
            out.append(pymupdf.open(stream=_with_view(data, x, y, w, h, unit_scale, unit),
                                    filetype="svg"))
    return out or [whole]


def parse_ranges(text: str, count: int) -> list[int]:
    """'1-3, 5' → [0, 1, 2, 4] (1-based input, 0-based output); empty → all pages."""
    text = text.strip()
    if not text:
        return list(range(count))
    out: list[int] = []
    for part in re.split(r"[,;\s]+", text):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise ValueError(f"Plage invalide : « {part} »")
        a = int(m.group(1))
        b = int(m.group(2) or a)
        for n in range(min(a, b), max(a, b) + 1):
            if 1 <= n <= count and n - 1 not in out:
                out.append(n - 1)
    return out


def parse_manual(text: str, svg_count: int, pdf_count: int) -> dict[int, int]:
    """'1:3, 2:4-6' (SVG page : PDF page or range, 1-based) → {pdf index: svg index}."""
    mapping: dict[int, int] = {}
    for part in re.split(r"[,;\n]+", text):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d+)\s*(?::|->|→|=)\s*(\d+)(?:\s*-\s*(\d+))?", part)
        if not m:
            raise ValueError(f"Correspondance invalide : « {part} » (attendu : 1:3 ou 1:2-5)")
        s = int(m.group(1))
        first, last = int(m.group(2)), int(m.group(3) or m.group(2))
        for p in range(min(first, last), max(first, last) + 1):
            if 1 <= s <= svg_count and 1 <= p <= pdf_count:
                mapping[p - 1] = s - 1
    return mapping


def page_mapping(mode: str, svg_count: int, pdf_count: int, offset: int = 0,
                 manual: str = "", single_page: int = 0, ranges: str = "") -> dict[int, int]:
    """Which SVG page is drawn on each PDF page: {pdf index: svg index}."""
    if mode == OFFSET:
        return {k + offset: k for k in range(svg_count) if 0 <= k + offset < pdf_count}
    if mode == MANUAL:
        return parse_manual(manual, svg_count, pdf_count)
    single_page = min(max(single_page, 0), svg_count - 1)
    return {i: single_page for i in parse_ranges(ranges, pdf_count)}


# ---- on-screen layer ------------------------------------------------------------
@dataclass
class SvgSettings:
    path: str = ""
    mode: str = OFFSET
    offset: int = 0
    manual: str = ""
    single_page: int = 0
    ranges: str = ""
    opacity: float = 0.7
    fit: bool = False      # scale each SVG page to the PDF page instead of 1:1 (mm)
    visible: bool = True
    mapping: dict[int, int] = field(default_factory=dict)


class SvgLayer:
    """Draws the mapped SVG page over each PDF page (view-only)."""

    def __init__(self, view):
        self.view = view
        self.settings = SvgSettings()
        self.svg: list[pymupdf.Document] | None = None
        self._cache: OrderedDict[tuple, Gdk.Texture] = OrderedDict()

    def load(self, path: str) -> None:
        with open(path, "rb") as f:
            data = f.read()
        self.svg = svg_pages(data)
        self.settings.path = path
        self._cache.clear()

    def clear(self) -> None:
        self.svg = None
        self.settings = SvgSettings()
        self._cache.clear()
        self.view.redraw()

    def update_mapping(self) -> None:
        s = self.settings
        doc = self.view.document
        if self.svg is None or doc is None:
            s.mapping = {}
        else:
            s.mapping = page_mapping(s.mode, len(self.svg), doc.page_count, s.offset,
                                     s.manual, s.single_page, s.ranges)
        self._cache.clear()
        self.view.redraw()

    def _texture(self, svg_index: int, scale: float) -> Gdk.Texture:
        key = (svg_index, round(scale, 3))
        texture = self._cache.get(key)
        if texture is None:
            pix = self.svg[svg_index][0].get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=True)
            texture = Gdk.MemoryTexture.new(pix.width, pix.height, Gdk.MemoryFormat.R8G8B8A8,
                                            GLib.Bytes.new(pix.samples), pix.stride)
            self._cache[key] = texture
            while len(self._cache) > 12:
                self._cache.popitem(last=False)
        else:
            self._cache.move_to_end(key)
        return texture

    def snapshot_page(self, page_widget, snapshot) -> None:
        s = self.settings
        if self.svg is None or not s.visible:
            return
        svg_index = s.mapping.get(page_widget.index)
        if svg_index is None:
            return
        clip = self.svg[svg_index][0].rect
        w, h = page_widget.get_width(), page_widget.get_height()
        if s.fit:
            dw, dh = w, h
        else:  # same physical size: 1 pt of the SVG = 1 pt of the PDF
            dw, dh = clip.width * page_widget.scale, clip.height * page_widget.scale
        # render at device resolution, but keep big pages reasonable
        device = page_widget.get_scale_factor()
        scale = min(dw * device / max(clip.width, 1), 4000 / max(clip.width, clip.height, 1))
        texture = self._texture(svg_index, scale)
        snapshot.push_clip(Graphene.Rect().init(0, 0, w, h))
        snapshot.push_opacity(s.opacity)
        snapshot.append_texture(texture, Graphene.Rect().init(0, 0, dw, dh))
        snapshot.pop()
        snapshot.pop()


# ---- settings dialog ---------------------------------------------------------------
class SvgOverlayDialog(Adw.Dialog):
    """Choose the SVG, how its pages map onto the PDF and how it is shown."""

    __gtype_name__ = "PimpPdfSvgOverlayDialog"

    def __init__(self, window, layer: SvgLayer):
        super().__init__(title="Calque SVG", content_width=620)
        self.window = window
        self.layer = layer
        self._loading = True
        s = layer.settings

        # changes are previewed live; Cancel (or Escape) restores what was there before
        self._applied = False
        self._saved = (dataclasses.replace(s, mapping=dict(s.mapping)), layer.svg)
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel = Gtk.Button(label="Annuler")
        cancel.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel)
        apply = Gtk.Button(label="Appliquer", css_classes=["suggested-action"])
        apply.connect("clicked", self._apply)
        header.pack_end(apply)
        toolbar.add_top_bar(header)
        self.banner = Adw.Banner(revealed=False)
        toolbar.add_top_bar(self.banner)
        self.connect("closed", self._on_closed)
        page = Adw.PreferencesPage()

        source = Adw.PreferencesGroup(title="Fichier",
                                      description="Affiché par-dessus les pages, à l'écran "
                                                  "uniquement : le PDF n'est pas modifié. "
                                                  "Aperçu en direct ; « Annuler » revient en arrière.")
        self.file_row = Adw.ActionRow(title="Aucun SVG", subtitle="")
        choose = Gtk.Button(label="Choisir…", valign=Gtk.Align.CENTER)
        choose.connect("clicked", self._choose)
        self.file_row.add_suffix(choose)
        remove = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                            tooltip_text="Retirer le calque", css_classes=["flat"])
        remove.connect("clicked", self._remove)
        self.file_row.add_suffix(remove)
        source.add(self.file_row)
        page.add(source)

        mapping = Adw.PreferencesGroup(title="Correspondance des pages")
        self.mode_row = Adw.ComboRow(title="Mode", model=Gtk.StringList.new(
            ["À la suite", "Manuel", "Une page SVG répétée"]))
        self.mode_row.set_subtitle("À la suite : page 1, 2, 3… du SVG sur les pages PDF à partir "
                                   "d'un décalage")
        self.mode_row.connect("notify::selected", self._changed)
        mapping.add(self.mode_row)
        self.offset_row = Adw.SpinRow.new_with_range(-999, 999, 1)
        self.offset_row.set_title("La page SVG 1 va sur la page PDF")
        self.offset_row.connect("notify::value", self._changed)
        mapping.add(self.offset_row)
        self.manual_row = Adw.EntryRow(
            title="page SVG : page(s) PDF — ex. « 1:5 » ou « 1:1-5, 2:6 »")
        self.manual_row.connect("changed", self._changed)
        mapping.add(self.manual_row)
        self.single_row = Adw.SpinRow.new_with_range(1, 999, 1)
        self.single_row.set_title("Page SVG à utiliser")
        self.single_row.connect("notify::value", self._changed)
        mapping.add(self.single_row)
        self.ranges_row = Adw.EntryRow(title="Pages PDF (ex. 1-3, 5 ; vide = toutes)")
        self.ranges_row.connect("changed", self._changed)
        mapping.add(self.ranges_row)
        self.summary = Gtk.Label(xalign=0, wrap=True, margin_top=8, css_classes=["dim-label", "caption"])
        mapping.add(self.summary)
        page.add(mapping)

        display = Adw.PreferencesGroup(title="Affichage")
        self.visible_row = Adw.SwitchRow(title="Afficher le calque")
        self.visible_row.connect("notify::active", self._changed)
        display.add(self.visible_row)
        self.fit_row = Adw.SwitchRow(title="Ajuster à la taille de la page",
                                     subtitle="Sinon, taille réelle (1 mm du SVG = 1 mm du PDF)")
        self.fit_row.connect("notify::active", self._changed)
        display.add(self.fit_row)
        opacity = Adw.ActionRow(title="Opacité")
        self.opacity = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.1, 1.0, 0.05)
        self.opacity.set_hexpand(True)
        self.opacity.set_size_request(200, -1)
        self.opacity.connect("value-changed", self._changed)
        opacity.add_suffix(self.opacity)
        display.add(opacity)
        page.add(display)

        toolbar.set_content(page)
        self.set_child(toolbar)

        self.mode_row.set_selected([OFFSET, MANUAL, SINGLE].index(s.mode))
        self.offset_row.set_value(s.offset + 1)
        self.manual_row.set_text(s.manual)
        self.single_row.set_value(s.single_page + 1)
        self.ranges_row.set_text(s.ranges)
        self.visible_row.set_active(s.visible)
        self.fit_row.set_active(s.fit)
        self.opacity.set_value(s.opacity)
        self._loading = False
        self._refresh()

    def _apply(self, _b) -> None:
        self._applied = True
        self.close()

    def _on_closed(self, _dialog) -> None:
        if self._applied:
            return
        settings, svg = self._saved
        self.layer.settings = settings
        self.layer.svg = svg
        self.layer._cache.clear()
        try:
            self.layer.update_mapping()
        except ValueError:
            self.layer.view.redraw()

    def _choose(self, _b) -> None:
        dialog = Gtk.FileDialog(title="Choisir un SVG")
        flt = Gtk.FileFilter(name="Images SVG")
        flt.add_mime_type("image/svg+xml")
        flt.add_suffix("svg")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dialog.set_filters(filters)
        dialog.open(self.window, None, self._chosen)

    def _chosen(self, dialog, result) -> None:
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        self.load(file.get_path())

    def load(self, path: str) -> None:
        try:
            self.layer.load(path)
        except Exception as exc:  # noqa: BLE001
            self.banner.set_title(f"SVG illisible : {exc}")
            self.banner.set_revealed(True)
            return
        self.banner.set_revealed(False)
        self._changed()

    def _remove(self, _b) -> None:
        self.layer.clear()
        self._refresh()

    def _changed(self, *_args) -> None:
        if self._loading:
            return
        s = self.layer.settings
        s.mode = [OFFSET, MANUAL, SINGLE][self.mode_row.get_selected()]
        s.offset = int(self.offset_row.get_value()) - 1
        s.manual = self.manual_row.get_text()
        s.single_page = int(self.single_row.get_value()) - 1
        s.ranges = self.ranges_row.get_text()
        s.visible = self.visible_row.get_active()
        s.fit = self.fit_row.get_active()
        s.opacity = self.opacity.get_value()
        try:
            self.layer.update_mapping()
            self.banner.set_revealed(False)
        except ValueError as exc:
            self.banner.set_title(str(exc))
            self.banner.set_revealed(True)
        self._refresh()

    def _refresh(self) -> None:
        s = self.layer.settings
        loaded = self.layer.svg is not None
        self.file_row.set_title(os.path.basename(s.path) if loaded else "Aucun SVG")
        self.file_row.set_subtitle(f"{len(self.layer.svg)} page(s) SVG" if loaded else "")
        mode = s.mode
        self.mode_row.set_subtitle({
            OFFSET: "Pages SVG 1, 2, 3… sur les pages PDF qui se suivent",
            MANUAL: "Chaque page SVG sur la page PDF de votre choix",
            SINGLE: "Une même page SVG sur plusieurs pages PDF"}[mode])
        self.offset_row.set_visible(mode == OFFSET)
        self.manual_row.set_visible(mode == MANUAL)
        self.single_row.set_visible(mode == SINGLE)
        self.ranges_row.set_visible(mode == SINGLE)
        if loaded:
            self.single_row.get_adjustment().set_upper(len(self.layer.svg))
            pages = sorted(s.mapping)
            if pages:
                shown = ", ".join(f"{s.mapping[p] + 1}→{p + 1}" for p in pages[:10])
                more = f" … (+{len(pages) - 10})" if len(pages) > 10 else ""
                self.summary.set_text(f"SVG → PDF : {shown}{more}")
            else:
                self.summary.set_text("Aucune page PDF ne reçoit le calque avec ces réglages.")
        else:
            self.summary.set_text("")


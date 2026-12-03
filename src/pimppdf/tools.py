# SPDX-License-Identifier: AGPL-3.0-or-later
"""Interactive tools on the page.

Selection tool
    drag over text → text selection (Ctrl+C copies it); click a field → fill it;
    click an added text → select it (black frame), drag it to move it,
    Delete removes it, double-click edits it in place.
Text tool
    click on the page → new text edited in place; the style bar (font, size,
    colour, alignment) applies to the text being edited or selected.
Highlight tool
    drag over text → highlight; click a highlight → change colour / delete.
"""

from __future__ import annotations

import itertools

import pymupdf
from gi.repository import Gdk, GLib, Graphene, Gtk

from .annotations import (FONTS, PADDING, AddAnnot, DeleteAnnot, EditAnnot, SetFieldValue,
                          app_annot_at, moved_spec, text_spec, widget_at, widget_value)

SELECT, TEXT, HIGHLIGHT, CROP, SIGN = "select", "text", "highlight", "crop", "sign"

HIGHLIGHT_COLORS = {
    "Jaune": (1.0, 0.92, 0.23),
    "Vert": (0.56, 0.93, 0.47),
    "Bleu": (0.53, 0.81, 0.98),
    "Rose": (0.98, 0.6, 0.8),
    "Orange": (1.0, 0.7, 0.35),
}
CSS_FAMILIES = {"helv": "Helvetica, Arial, 'Liberation Sans', sans-serif",
                "tiro": "'Times New Roman', Times, 'Liberation Serif', serif",
                "cour": "'Courier New', Courier, 'Liberation Mono', monospace"}

FIELD_CHOICE = (pymupdf.PDF_WIDGET_TYPE_COMBOBOX, pymupdf.PDF_WIDGET_TYPE_LISTBOX)
FIELD_TOGGLE = (pymupdf.PDF_WIDGET_TYPE_CHECKBOX, pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON)
_editor_ids = itertools.count(1)


def _rgba(rgb, alpha=1.0) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.red, c.green, c.blue, c.alpha = rgb[0], rgb[1], rgb[2], alpha
    return c


SELECTION_RGBA = _rgba((0.21, 0.52, 0.89), 0.30)
FRAME_RGBA = _rgba((0, 0, 0), 0.9)
GHOST_RGBA = _rgba((0.21, 0.52, 0.89), 0.9)


class InlineEditor:
    """A GtkTextView placed over the page to type a free text in place."""

    def __init__(self, controller: "ToolController", page_widget, index: int,
                 origin: tuple[float, float], nm: str | None, spec: dict | None):
        self.controller = controller
        self.page_widget = page_widget
        self.index = index
        self.origin = origin
        self.nm = nm
        self.spec = spec
        self.style = dict(controller.style)
        if spec:
            self.style.update(font=spec.get("font", "helv"), fontsize=spec["fontsize"],
                              color=tuple(spec["color"]), align=spec.get("align", 0))
        self._closed = False
        self.css_class = f"pdf-editor-{next(_editor_ids)}"
        self.provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), self.provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self.view = Gtk.TextView(wrap_mode=Gtk.WrapMode.NONE, accepts_tab=False,
                                 css_classes=["pdf-editor", self.css_class])
        self.view.get_buffer().set_text(spec["text"] if spec else "")
        self.view.get_buffer().connect("changed", lambda *_: self._resize())
        keys = Gtk.EventControllerKey.new()
        keys.connect("key-pressed", self._on_key)
        self.view.add_controller(keys)
        focus = Gtk.EventControllerFocus.new()
        focus.connect("leave", lambda *_: GLib.idle_add(self._focus_lost))
        self.view.add_controller(focus)
        self.apply_style()
        GLib.idle_add(lambda: self.view.grab_focus() and False)

    @property
    def scale(self) -> float:
        return self.page_widget.scale

    def apply_style(self) -> None:
        s = self.scale
        px = self.style["fontsize"] * s
        r, g, b = (round(c * 255) for c in self.style["color"])
        align = ["left", "center", "right"][self.style.get("align", 0)]
        pad = PADDING * s
        self.provider.load_from_string(
            f".{self.css_class}, .{self.css_class} text {{"
            f" font-family: {CSS_FAMILIES[self.style['font']]}; font-size: {px:.2f}px;"
            f" color: rgb({r},{g},{b}); background-color: white; }}"
            f" .{self.css_class} {{ border: 1.5px solid black; padding: {pad:.1f}px; }}")
        self.view.set_justification([Gtk.Justification.LEFT, Gtk.Justification.CENTER,
                                     Gtk.Justification.RIGHT][self.style.get("align", 0)])
        x0, y0 = self.origin
        rect = self.page_widget.to_widget([x0, y0, x0 + 1, y0 + 1])
        min_size = (0, 0)
        if self.spec:
            old = self.page_widget.to_widget(self.spec["rect"])
            min_size = (int(old.get_width()), int(old.get_height()))
        self._base_min = min_size
        if self.page_widget.editor is not self.view:
            self.page_widget.set_editor(self.view, rect.get_x(), rect.get_y(), min_size)
        else:
            self.page_widget.editor_pos = (rect.get_x(), rect.get_y())
        self._resize()

    def _resize(self) -> None:
        """Size the editor to its text (GtkTextView reports its natural size lazily)."""
        text = self.view.get_buffer().get_property("text") or " "
        layout = self.view.create_pango_layout(text.replace("\n", " \n") + " ")
        width, height = layout.get_pixel_size()
        pad = 2 * PADDING * self.scale + 6
        self.page_widget.editor_min = (max(self._base_min[0], int(width + pad + 4)),
                                       max(self._base_min[1], int(height + pad)))
        self.page_widget.queue_allocate()

    def set_style(self, **changes) -> None:
        self.style.update(changes)
        self.apply_style()

    @property
    def text(self) -> str:
        return self.view.get_buffer().get_property("text").rstrip()

    def _on_key(self, _c, keyval, _code, state) -> bool:
        if keyval == Gdk.KEY_Escape or (keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)
                                        and state & Gdk.ModifierType.CONTROL_MASK):
            self.controller.finish_editing()
            return True
        return False

    def _focus_lost(self) -> bool:
        # focus moved to the style bar → keep editing
        root = self.view.get_root()
        focus = root.get_focus() if root else None
        bar = self.controller.window.text_bar
        if focus is not None and (focus.is_ancestor(bar) or focus is bar):
            return False
        if not self._closed:
            self.controller.finish_editing()
        return False

    def close(self) -> None:
        self._closed = True
        if self.page_widget.editor is self.view:
            self.page_widget.set_editor(None)
        Gtk.StyleContext.remove_provider_for_display(Gdk.Display.get_default(), self.provider)


class ToolController:
    def __init__(self, window):
        self.window = window
        self.tool = SELECT
        self.highlight_color = HIGHLIGHT_COLORS["Jaune"]
        self.style = {"font": "helv", "fontsize": 12, "color": (0, 0, 0), "align": 0}
        self.selected: tuple[int, str] | None = None        # (page, nm) of a selected added text
        self.text_selection: tuple[int, int, int] | None = None  # (page, first word, last word)
        self.editor: InlineEditor | None = None
        self._drag = None   # dict describing the current drag
        self._moved = False
        self._words_cache: dict[tuple, list] = {}
        self._popover: Gtk.Popover | None = None

    @property
    def document(self):
        return self.window.document

    @property
    def view(self):
        return self.window.view

    # ---- tool & state -------------------------------------------------------
    def set_tool(self, tool: str) -> None:
        if self.editor and tool != TEXT:
            self.finish_editing()
        crop = getattr(self.window, "crop", None)
        if crop is not None and self.tool == CROP and tool != CROP:
            crop.deactivate()
        signer = getattr(self.window, "signer", None)
        if signer is not None and self.tool == SIGN and tool != SIGN:
            signer.deactivate()
        previous, self.tool = self.tool, tool
        self._drag = None
        if tool != SELECT:
            self.clear_text_selection()
        if tool == CROP:
            self.selected = None
            if crop is not None and previous != CROP:
                crop.activate()
        crop_bar = getattr(self.window, "crop_bar", None)
        if crop_bar is not None:
            crop_bar.set_reveal_child(tool == CROP)
        sign_bar = getattr(self.window, "sign_bar", None)
        if sign_bar is not None:
            sign_bar.set_reveal_child(tool == SIGN)
        self._refresh_overlays()
        self._notify()

    def _notify(self) -> None:
        """Show / update the text style bar."""
        bar = getattr(self.window, "text_bar", None)
        if bar is None:
            return
        spec = self.selected_spec()
        if self.editor:
            bar.load(self.editor.style)
        elif spec:
            bar.load({"font": spec.get("font", "helv"), "fontsize": spec["fontsize"],
                      "color": tuple(spec["color"]), "align": spec.get("align", 0)})
        else:
            bar.load(self.style)
        bar.set_reveal_child(self.tool == TEXT or self.editor is not None or spec is not None)

    def document_changed(self) -> None:
        """Drop state that no longer matches the document."""
        if self.selected and not self.selected_spec():
            self.selected = None
        if self.text_selection and self.text_selection[0] >= self.document.page_count:
            self.text_selection = None
        if self.tool == CROP:
            self.window.crop.document_changed()
        self._refresh_overlays()
        self._notify()

    def escape(self) -> bool:
        if self.tool == CROP:
            return self.window.crop.escape()
        if self.tool == SIGN:
            return False  # Escape leaves the signature tool (placement dropped)
        if self.editor:
            self.finish_editing()
            return True
        if self.selected or self.text_selection:
            self.selected = None
            self.clear_text_selection()
            self._refresh_overlays()
            self._notify()
            return True
        return False

    # ---- overlays -------------------------------------------------------------
    def _refresh_overlays(self, ghost=None) -> None:
        pages = set(self.view.overlays)
        items: dict[int, list] = {}
        if self.text_selection:
            index, i0, i1 = self.text_selection
            page = self.document.doc[index]
            items.setdefault(index, []).extend((r, SELECTION_RGBA, "fill")
                                               for r in self._line_rects(page, i0, i1))
        if self.selected and not self.editor:
            spec = self.selected_spec()
            if spec:
                items.setdefault(self.selected[0], []).append((spec["rect"], FRAME_RGBA, "frame"))
        if ghost:
            index, rect, rgba, kind = ghost
            items.setdefault(index, []).append((rect, rgba, kind))
        if self.tool == CROP:
            for index, extra in self.window.crop.overlay_items().items():
                items.setdefault(index, []).extend(extra)
        for index in pages | set(items):
            self.view.set_overlay(index, items.get(index))

    def refresh_overlays(self) -> None:
        self._refresh_overlays()

    # ---- dispatch ---------------------------------------------------------------
    def event(self, kind, page_widget, x, y, n_press, gesture):
        index = page_widget.index
        page = self.document.doc[index]
        point = page_widget.to_page(x, y)
        er = page_widget.editor_rect()
        if er is not None and er.contains_point(Graphene.Point().init(x, y)):
            return  # the inline editor handles its own events
        if self.tool == CROP:
            self.window.crop.event(kind, page_widget, x, y, gesture)
            return
        if self.tool == SIGN:
            self.window.signer.event(kind, page_widget, x, y, gesture)
            return
        if kind == "motion":
            self._update_cursor(page_widget, page, point)
            return
        if self.tool == HIGHLIGHT:
            self._highlight_event(kind, page_widget, page, point, x, y)
            return

        if kind == "press":
            if self.editor:
                self.finish_editing()
            hit = app_annot_at(page, point, kinds=("text",))
            if n_press == 2 and hit:
                self._claim(gesture)
                self.edit_annot(page_widget, index, *hit)
                return
            if n_press != 1:
                return
            field = widget_at(page, point)
            if field is not None:
                self._claim(gesture)
                self._field(page_widget, x, y, index, field)
                return
            if hit:
                self.selected = (index, hit[0])
                self.clear_text_selection()
            else:
                self.selected = None
                self.clear_text_selection()
                if self.tool == TEXT:
                    self._claim(gesture)
                    self.new_text(page_widget, index, point)
            self._refresh_overlays()
            self._notify()
        elif kind == "drag-begin":
            self._moved = False
            hit = app_annot_at(page, point, kinds=("text",))
            if hit and self.tool in (SELECT, TEXT):
                self._drag = {"mode": "move", "index": index, "nm": hit[0], "spec": hit[1],
                              "start": point}
                page_widget.set_cursor_from_name("grabbing")
            elif self.tool == SELECT and widget_at(page, point) is None:
                start = self._word_at(page, point, tolerance=10)
                self._drag = {"mode": "text", "index": index, "start": start} if start is not None else None
        elif kind == "drag-update" and self._drag and self._drag["index"] == index:
            self._moved = True
            if self._drag["mode"] == "move":
                d = self._drag
                ghost = moved_spec(d["spec"], point.x - d["start"].x, point.y - d["start"].y)["rect"]
                self._refresh_overlays(ghost=(index, ghost, GHOST_RGBA, "frame"))
            elif self._drag["mode"] == "text":
                end = self._word_at(page, point, tolerance=40)
                if end is not None:
                    self.text_selection = (index, self._drag["start"], end)
                    self._refresh_overlays()
        elif kind == "drag-end" and self._drag and self._drag["index"] == index:
            d, self._drag = self._drag, None
            if d["mode"] == "move" and self._moved:
                dx, dy = point.x - d["start"].x, point.y - d["start"].y
                if abs(dx) + abs(dy) > 0.5:
                    self.selected = (index, d["nm"])
                    self.window.run_command(EditAnnot(index, d["nm"], d["spec"],
                                                      moved_spec(d["spec"], dx, dy), "Déplacer le texte"))
                page_widget.set_cursor_from_name("grab")
            self._refresh_overlays()
            self._notify()

    @staticmethod
    def _claim(gesture) -> None:
        if gesture is not None:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _update_cursor(self, page_widget, page, point) -> None:
        if self._drag and self._drag["mode"] == "move":
            name = "grabbing"
        elif widget_at(page, point) is not None:
            name = "pointer"
        elif self.tool in (SELECT, TEXT) and app_annot_at(page, point, kinds=("text",)):
            name = "grab"
        elif self.tool == TEXT:
            name = "text"
        elif self.tool == SELECT:
            name = "text" if self._word_at(page, point, tolerance=1) is not None else None
        else:
            name = "text" if self._word_at(page, point, tolerance=2) is not None else "crosshair"
        current = page_widget.get_cursor()
        if (current.get_name() if current else None) != name:
            page_widget.set_cursor_from_name(name)

    # ---- added texts ------------------------------------------------------------
    def selected_spec(self) -> dict | None:
        if not self.selected or self.selected[0] >= self.document.page_count:
            return None
        from .annotations import annot_spec, find_annot
        page = self.document.doc[self.selected[0]]
        annot = find_annot(page, self.selected[1])
        return annot_spec(page, annot) if annot else None

    def new_text(self, page_widget, index, point) -> None:
        origin = (point.x - PADDING, point.y - self.style["fontsize"] * 0.6)
        self.editor = InlineEditor(self, page_widget, index, origin, None, None)
        self._notify()

    def edit_annot(self, page_widget, index, nm, spec) -> None:
        if self.tool != TEXT:
            self.window.tool_buttons[TEXT].set_active(True)  # → set_tool(TEXT)
        self.selected = (index, nm)
        self.editor = InlineEditor(self, page_widget, index, (spec["rect"][0], spec["rect"][1]), nm, spec)
        self._refresh_overlays()
        self._notify()

    def finish_editing(self) -> None:
        editor, self.editor = self.editor, None
        if editor is None:
            return
        text = editor.text
        editor.close()
        if editor.spec:
            if not text:
                self.selected = None
                self.window.run_command(DeleteAnnot(editor.index, editor.nm, editor.spec))
            else:
                new = text_spec(editor.origin, text, editor.style)
                if new != editor.spec:
                    self.window.run_command(EditAnnot(editor.index, editor.nm, editor.spec, new,
                                                      "Modifier le texte"))
                self.selected = (editor.index, editor.nm)
        elif text:
            command = AddAnnot(editor.index, text_spec(editor.origin, text, editor.style))
            self.window.run_command(command)
            self.selected = (editor.index, command.nm)
        self._refresh_overlays()
        self._notify()

    def apply_style(self, **changes) -> None:
        """From the style bar: edited text, selected text, and defaults for new texts."""
        self.style.update(changes)
        if self.editor:
            self.editor.set_style(**changes)
            return
        spec = self.selected_spec()
        if spec:
            index, nm = self.selected
            new = text_spec((spec["rect"][0], spec["rect"][1]), spec["text"],
                            {"font": spec.get("font", "helv"), "fontsize": spec["fontsize"],
                             "color": spec["color"], "align": spec.get("align", 0), **changes})
            if new != spec:
                self.window.run_command(EditAnnot(index, nm, spec, new, "Style du texte"))
            self._refresh_overlays()

    def delete_selected(self) -> bool:
        spec = self.selected_spec()
        if spec and not self.editor:
            index, nm = self.selected
            self.selected = None
            self.window.run_command(DeleteAnnot(index, nm, spec))
            self._notify()
            return True
        return False

    # ---- text selection -----------------------------------------------------------
    def clear_text_selection(self) -> None:
        self.text_selection = None

    def selected_text(self) -> str | None:
        if not self.text_selection:
            return None
        index, i0, i1 = self.text_selection
        lo, hi = sorted((i0, i1))
        words = self._words(self.document.doc[index])[lo:hi + 1]
        out, prev = "", None
        for w in words:
            key = (w[5], w[6])
            if prev is not None:
                out += "\n" if key[0] != prev[0] else (" " if key == prev else " ")
            out += w[4]
            prev = key
        return out or None

    # ---- popover helper ---------------------------------------------------------
    def _popover_at(self, page_widget, x, y, child: Gtk.Widget) -> Gtk.Popover:
        if self._popover is not None:
            self._popover.popdown()
        pop = Gtk.Popover(child=child, autohide=True, has_arrow=True)
        pop.set_parent(page_widget)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        pop.set_pointing_to(rect)
        pop.connect("closed", lambda p: GLib.idle_add(lambda: p.unparent() or False))
        self._popover = pop
        pop.popup()
        return pop

    # ---- forms -------------------------------------------------------------------
    def _field(self, page_widget, x, y, index, widget) -> None:
        ftype = widget.field_type
        if ftype in FIELD_TOGGLE:
            current = widget_value(widget)
            if ftype == pymupdf.PDF_WIDGET_TYPE_RADIOBUTTON and current:
                return
            self.window.run_command(SetFieldValue(index, widget.xref, not current))
            return
        if ftype == pymupdf.PDF_WIDGET_TYPE_SIGNATURE:
            self.window.toast("Champ de signature : disponible avec le module signature")
            return
        if ftype == pymupdf.PDF_WIDGET_TYPE_BUTTON:
            return
        xref = widget.xref
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8,
                      margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
        title = Gtk.Label(label=widget.field_label or widget.field_name or "Champ", xalign=0)
        title.add_css_class("heading")
        box.append(title)
        if ftype in FIELD_CHOICE:
            choices = [c if isinstance(c, str) else c[1] for c in (widget.choice_values or [])]
            dropdown = Gtk.DropDown.new_from_strings(choices or [""])
            if widget.field_value in choices:
                dropdown.set_selected(choices.index(widget.field_value))
            box.append(dropdown)
            get_value = lambda: choices[dropdown.get_selected()] if choices else ""  # noqa: E731
        elif widget.field_flags & pymupdf.PDF_TX_FIELD_IS_MULTILINE:
            view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False)
            view.get_buffer().set_text(widget.field_value or "")
            box.append(Gtk.ScrolledWindow(child=view, min_content_height=90, min_content_width=280))
            get_value = lambda: view.get_buffer().get_property("text")  # noqa: E731
        else:
            entry = Gtk.Entry(text=widget.field_value or "", width_chars=28)
            if widget.text_maxlen:
                entry.set_max_length(widget.text_maxlen)
            box.append(entry)
            get_value = entry.get_text
            entry.connect("activate", lambda *_: apply())
        buttons = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        ok = Gtk.Button(label="Valider", css_classes=["suggested-action"])
        buttons.append(ok)
        box.append(buttons)
        pop = self._popover_at(page_widget, x, y, box)

        def apply(*_):
            value = get_value()
            pop.popdown()
            if value != (widget.field_value or ""):
                self.window.run_command(SetFieldValue(index, xref, value))
        ok.connect("clicked", apply)

    # ---- words ---------------------------------------------------------------------
    def _words(self, page) -> list:
        key = self.document.page_key(page.number)
        words = self._words_cache.get(key)
        if words is None:
            words = page.get_text("words", sort=False)
            self._words_cache = {key: words}
        return words

    def _word_at(self, page, point, tolerance=6.0):
        best, best_d = None, tolerance
        for i, w in enumerate(self._words(page)):
            r = pymupdf.Rect(w[:4])
            if r.contains(point):
                return i
            dx = max(r.x0 - point.x, 0, point.x - r.x1)
            dy = max(r.y0 - point.y, 0, point.y - r.y1)
            d = (dx * dx + dy * dy) ** 0.5
            if d < best_d:
                best, best_d = i, d
        return best

    def _line_rects(self, page, i0, i1) -> list[list[float]]:
        words = self._words(page)
        lo, hi = sorted((i0, i1))
        lines: dict[tuple, pymupdf.Rect] = {}
        for w in words[lo:hi + 1]:
            key = (w[5], w[6])
            r = pymupdf.Rect(w[:4])
            lines[key] = lines[key] | r if key in lines else r
        return [list(r) for r in lines.values()]

    # ---- highlight -------------------------------------------------------------------
    def _highlight_event(self, kind, page_widget, page, point, x, y) -> None:
        index = page_widget.index
        if kind == "drag-begin":
            self._moved = False
            start = self._word_at(page, point, tolerance=12)
            if start is None:
                if not self._words(page):
                    self.window.toast("Pas de texte sélectionnable sur cette page")
                self._drag = None
                return
            self._drag = {"mode": "highlight", "index": index, "words": [start, start]}
            self._highlight_preview(page)
        elif kind == "drag-update" and self._drag and self._drag["index"] == index:
            self._moved = True
            end = self._word_at(page, point, tolerance=40)
            if end is not None and end != self._drag["words"][1]:
                self._drag["words"][1] = end
                self._highlight_preview(page)
        elif kind == "drag-end" and self._drag and self._drag["index"] == index:
            rects = self._line_rects(page, *self._drag["words"])
            self._drag = None
            self.view.set_overlay(index, None)
            if rects and self._moved:  # a plain click does not highlight
                self.window.run_command(AddAnnot(index, {"kind": "highlight", "rects": rects,
                                                         "color": list(self.highlight_color)}))
        elif kind == "release":
            hit = app_annot_at(page, point, kinds=("highlight",))
            if hit and not self._moved:
                self._highlight_menu(page_widget, x, y, index, hit)

    def _highlight_preview(self, page) -> None:
        rects = self._line_rects(page, *self._drag["words"])
        colour = _rgba(self.highlight_color, 0.45)
        self.view.set_overlay(self._drag["index"], [(r, colour) for r in rects])

    def _highlight_menu(self, page_widget, x, y, index, hit) -> None:
        nm, spec = hit
        box = Gtk.Box(spacing=6, margin_top=4, margin_bottom=4, margin_start=4, margin_end=4)
        pop = None
        for name, rgb in HIGHLIGHT_COLORS.items():
            button = Gtk.Button(tooltip_text=name, css_classes=["flat"])
            button.set_child(_swatch(rgb))
            button.connect("clicked", lambda _b, rgb=rgb: (pop.popdown(), self.window.run_command(
                EditAnnot(index, nm, spec, dict(spec, color=list(rgb))))))
            box.append(button)
        delete = Gtk.Button(icon_name="edit-delete-symbolic", tooltip_text="Supprimer le surlignage",
                            css_classes=["flat"])
        delete.connect("clicked", lambda *_: (pop.popdown(),
                                              self.window.run_command(DeleteAnnot(index, nm, spec))))
        box.append(delete)
        pop = self._popover_at(page_widget, x, y, box)


class _Swatch(Gtk.Widget):
    __gtype_name__ = "PimpPdfSwatch"

    def __init__(self, rgb):
        super().__init__()
        self.rgb = rgb

    def do_measure(self, orientation, for_size):
        return 18, 18, -1, -1

    def do_snapshot(self, snapshot):
        snapshot.append_color(_rgba(self.rgb), Graphene.Rect().init(0, 0, self.get_width(),
                                                                    self.get_height()))


def _swatch(rgb) -> Gtk.Widget:
    return _Swatch(rgb)


def color_menu(controller: ToolController, on_pick) -> Gtk.Popover:
    """Palette popover for the highlight colour."""
    box = Gtk.Box(spacing=6, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
    pop = Gtk.Popover(child=box)
    for name, rgb in HIGHLIGHT_COLORS.items():
        button = Gtk.Button(tooltip_text=name, css_classes=["flat"])
        button.set_child(_swatch(rgb))

        def pick(_b, rgb=rgb):
            controller.highlight_color = rgb
            pop.popdown()
            on_pick(rgb)
        button.connect("clicked", pick)
        box.append(button)
    return pop


class TextStyleBar(Gtk.Revealer):
    """Second thin bar: font, size, colour and alignment of added texts."""

    def __init__(self, controller: ToolController):
        super().__init__(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, reveal_child=False)
        self.controller = controller
        self._loading = False
        box = Gtk.Box(spacing=8, css_classes=["tool-strip", "text-style-bar"])
        box.append(Gtk.Label(label="Texte", css_classes=["dim-label"]))
        self.fonts = list(FONTS)
        self.font = Gtk.DropDown.new_from_strings([FONTS[f] for f in self.fonts])
        self.font.connect("notify::selected", lambda *_: self._changed(font=self.fonts[self.font.get_selected()]))
        box.append(self.font)
        self.size = Gtk.SpinButton.new_with_range(5, 144, 1)
        self.size.set_tooltip_text("Taille (pt)")
        self.size.connect("value-changed", lambda *_: self._changed(fontsize=self.size.get_value()))
        box.append(self.size)
        self.color = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False),
                                           tooltip_text="Couleur du texte")
        self.color.connect("notify::rgba", lambda *_: self._changed(color=self._rgb()))
        box.append(self.color)
        aligns = Gtk.Box(css_classes=["linked"])
        self.align_buttons = []
        group = None
        for i, (icon, tip) in enumerate((("format-justify-left-symbolic", "Aligner à gauche"),
                                          ("format-justify-center-symbolic", "Centrer"),
                                          ("format-justify-right-symbolic", "Aligner à droite"))):
            b = Gtk.ToggleButton(icon_name=icon, tooltip_text=tip, group=group, css_classes=["flat"])
            group = group or b
            b.connect("toggled", lambda b, i=i: b.get_active() and self._changed(align=i))
            self.align_buttons.append(b)
            aligns.append(b)
        box.append(aligns)
        hint = Gtk.Label(label="Double-clic pour modifier · glisser pour déplacer · Suppr pour effacer",
                         hexpand=True, xalign=1, css_classes=["dim-label", "caption"],
                         ellipsize=3)
        box.append(hint)
        self.set_child(box)

    def _rgb(self):
        c = self.color.get_rgba()
        return (round(c.red, 3), round(c.green, 3), round(c.blue, 3))

    def load(self, style: dict) -> None:
        self._loading = True
        self.font.set_selected(self.fonts.index(style.get("font", "helv")))
        self.size.set_value(style["fontsize"])
        self.color.set_rgba(_rgba(style["color"]))
        self.align_buttons[style.get("align", 0)].set_active(True)
        self._loading = False

    def _changed(self, **changes) -> None:
        if not self._loading:
            self.controller.apply_style(**changes)

# SPDX-License-Identifier: AGPL-3.0-or-later
"""Field tool: a docked panel with the input types, a dialog for label / options.

* pick a type in the panel, then click or drag on the page → the dialog opens;
* click a field to select it, drag it or use the arrow keys (Shift: bigger steps);
* double-click a field to edit it again.
"""

from __future__ import annotations

import pymupdf
from gi.repository import Adw, Gdk, GLib, Gtk

from . import form_builder as fb


def _rgba(r, g, b, a) -> Gdk.RGBA:
    rgba = Gdk.RGBA()
    rgba.red, rgba.green, rgba.blue, rgba.alpha = r, g, b, a
    return rgba


GHOST_RGBA = _rgba(0.21, 0.52, 0.89, 0.9)
GHOST_FILL = _rgba(0.21, 0.52, 0.89, 0.15)
FRAME_RGBA = _rgba(0, 0, 0, 0.9)
DRAG_MIN_PX = 4
STEP, BIG_STEP = 1.0, 10.0   # arrow-key steps, in points

ICONS = {
    fb.TEXT: "insert-text-symbolic", fb.MULTILINE: "format-justify-left-symbolic",
    fb.NUMBER: "accessories-calculator-symbolic", fb.DATE: "x-office-calendar-symbolic",
    fb.PASSWORD: "dialog-password-symbolic", fb.CHECKBOX: "object-select-symbolic",
    fb.RADIO: "media-record-symbolic", fb.COMBOBOX: "pan-down-symbolic",
    fb.LISTBOX: "view-list-symbolic",
}


def _to_rgba(color) -> Gdk.RGBA:
    return _rgba(*color, 1.0)


def _from_rgba(rgba: Gdk.RGBA) -> tuple:
    return (round(rgba.red, 3), round(rgba.green, 3), round(rgba.blue, 3))


class StyleEditor(Adw.PreferencesGroup):
    """Font, size, alignment, text / background / border colours of a field."""

    def __init__(self, style: dict, on_change=None):
        super().__init__(title="Apparence")
        self.on_change = on_change
        self._loading = True
        self._fonts = list(fb.FONTS)

        self.font = Adw.ComboRow(title="Police", model=Gtk.StringList.new(list(fb.FONTS.values())))
        self.size = Adw.SpinRow.new_with_range(0, 72, 1)
        self.size.set_title("Taille (0 : automatique)")
        self.align = Adw.ComboRow(title="Alignement", model=Gtk.StringList.new(list(fb.ALIGNMENTS)))
        self.text_color, row_text = self._color_row("Couleur du texte")
        self.fill_switch, self.fill_color, row_fill = self._optional_color_row("Fond")
        self.border_switch, self.border_color, row_border = self._optional_color_row("Bordure")
        self.border_width = Adw.SpinRow.new_with_range(0.5, 10, 0.5)
        self.border_width.set_title("Épaisseur de la bordure")
        self.border_width.set_digits(1)
        self._text_rows = (self.font, self.size, self.align)
        for row in (self.font, self.size, self.align, row_text, row_fill, row_border, self.border_width):
            self.add(row)
        for widget, signal in ((self.font, "notify::selected"), (self.size, "notify::value"),
                               (self.align, "notify::selected"), (self.border_width, "notify::value")):
            widget.connect(signal, self._changed)
        self.set_style(style)

    def _color_row(self, title: str):
        button = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
        button.connect("notify::rgba", self._changed)
        row = Adw.ActionRow(title=title)
        row.add_suffix(button)
        return button, row

    def _optional_color_row(self, title: str):
        button, row = self._color_row(title)
        switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        switch.connect("notify::active", lambda s, _p: (button.set_sensitive(s.get_active()),
                                                         self._changed()))
        row.add_prefix(switch)
        return switch, button, row

    def set_style(self, style: dict) -> None:
        self._loading = True
        self.font.set_selected(self._fonts.index(style["font"]) if style["font"] in self._fonts else 0)
        self.size.set_value(style["fontsize"])
        self.align.set_selected(style["align"])
        self.text_color.set_rgba(_to_rgba(style["color"]))
        for switch, button, key in ((self.fill_switch, self.fill_color, "fill"),
                                    (self.border_switch, self.border_color, "border")):
            switch.set_active(style[key] is not None)
            button.set_sensitive(style[key] is not None)
            button.set_rgba(_to_rgba(style[key] or fb.DEFAULT_STYLE[key]))
        self.border_width.set_value(style["border_width"])
        self._loading = False

    def get(self) -> dict:
        return fb.make_style(
            font=self._fonts[self.font.get_selected()], fontsize=self.size.get_value(),
            color=_from_rgba(self.text_color.get_rgba()), align=self.align.get_selected(),
            fill=_from_rgba(self.fill_color.get_rgba()) if self.fill_switch.get_active() else None,
            border=_from_rgba(self.border_color.get_rgba()) if self.border_switch.get_active() else None,
            border_width=self.border_width.get_value())

    def set_kind(self, kind: str) -> None:
        """Text settings only make sense for fields that show text."""
        for row in self._text_rows:
            row.set_visible(kind in fb.TEXTUAL)

    def _changed(self, *_args) -> None:
        if not self._loading and self.on_change:
            self.on_change(self.get())


class FieldBuilderController:
    def __init__(self, window):
        self.window = window
        self.kind = fb.TEXT
        self.selected: tuple[int, int] | None = None   # (page, xref of any button of the field)
        self._drag: dict | None = None
        self._press_hit = False
        self._handled = False   # the current click/drag already led to a new field
        self._pending: tuple[int, tuple, dict] | None = None  # (page, rect, style) previewed in the dialog
        self.default_style = fb.make_style()   # look of the next fields (set in the panel)
        self.dialog_open = False
        # default size of a field dropped with a plain click (0 = the type's own size)
        self.default_size = {"enabled": True, "width": 160, "height": 20}
        self.panel: FieldPanel | None = None

    @property
    def document(self):
        return self.window.document

    # ---- lifecycle ----------------------------------------------------------
    def activate(self) -> None:
        self.selected = None
        self._changed()

    def deactivate(self) -> None:
        self.selected = None
        self._drag = None
        self._changed()

    def document_changed(self) -> None:
        if self.selected and self._selected_widget() is None:
            self.selected = None
            self._changed()

    def escape(self) -> bool:
        if self.selected or self._drag:
            self.selected = None
            self._drag = None
            self._changed()
            return True
        return False

    def _changed(self) -> None:
        self.window.tools.refresh_overlays()
        self.window.update_field_actions()
        if self.panel:
            self.panel.sync_selection()

    # ---- geometry -------------------------------------------------------------
    def _page_rect(self, page: pymupdf.Page) -> pymupdf.Rect:
        rect = page.rect * page.derotation_matrix
        rect.normalize()
        return rect

    def _selected_widget(self):
        if not self.selected or self.selected[0] >= self.document.page_count:
            return None
        return fb.find(self.document.doc[self.selected[0]], self.selected[1])

    def _selected_bounds(self) -> pymupdf.Rect | None:
        widget = self._selected_widget()
        if widget is None:
            return None
        return fb.bounds(fb.group_of(self.document.doc[self.selected[0]], widget))

    def overlay_items(self) -> dict[int, list]:
        items: dict[int, list] = {}
        box = self._selected_bounds()
        if box is not None:
            rect = box
            if self._drag and self._drag["mode"] == "move" and self._drag.get("delta"):
                dx, dy = self._drag["delta"]
                rect = box + (dx, dy, dx, dy)
            items.setdefault(self.selected[0], []).append((tuple(rect), FRAME_RGBA, "frame"))
        if self._pending is not None:
            index, rect, style = self._pending
            fill = _rgba(*style["fill"], 0.9) if style["fill"] else GHOST_FILL
            frame = _rgba(*style["border"], 0.9) if style["border"] else GHOST_RGBA
            items.setdefault(index, []).extend([(rect, fill, "fill"), (rect, frame, "frame")])
        if self._drag and self._drag["mode"] == "new" and self._drag.get("rect"):
            rect = self._drag["rect"]
            items.setdefault(self._drag["index"], []).extend(
                [(tuple(rect), GHOST_FILL, "fill"), (tuple(rect), GHOST_RGBA, "frame")])
        return items

    # ---- events (forwarded by the ToolController) -----------------------------------
    def event(self, kind, page_widget, x, y, n_press, gesture) -> None:
        index = page_widget.index
        page = self.document.doc[index]
        point = page_widget.to_page(x, y)
        if kind == "motion":
            hit = fb.field_at(page, point)
            name = "pointer" if hit else "crosshair"
            current = page_widget.get_cursor()
            if (current.get_name() if current else None) != name:
                page_widget.set_cursor_from_name(name)
            return
        if kind == "press":
            self._handled = False
            hit = fb.field_at(page, point)
            self._press_hit = hit is not None
            self.selected = (index, hit.xref) if hit else None
            self._changed()
            if hit is not None and n_press == 2:
                self._drag = None
                self.edit_selected()
        elif kind == "drag-begin":
            # GtkGestureDrag begins on press: claim it only once the pointer really moves, or
            # a plain click would be cancelled and never reach "release"
            self._drag = {"mode": "move" if self._press_hit else "new", "index": index,
                          "start": point, "start_px": (x, y), "delta": None, "rect": None,
                          "gesture": gesture}
        elif kind == "drag-update" and self._drag:
            self._drag_to(point, x, y)
        elif kind == "drag-end" and self._drag:
            self._drag_to(point, x, y)
            drag, self._drag = self._drag, None
            if drag["mode"] == "move":
                if drag["delta"]:
                    self._move(*drag["delta"])
                else:
                    self._changed()
            elif not self._handled:
                self._handled = True
                self._new_field(drag["index"], drag["rect"] or pymupdf.Rect(drag["start"], drag["start"]))
        elif kind == "release" and n_press == 1 and not self._press_hit and not self._handled:
            self._handled = True
            self._new_field(index, pymupdf.Rect(point, point))

    def _drag_to(self, point: pymupdf.Point, x: float, y: float) -> None:
        drag = self._drag
        sx, sy = drag["start_px"]
        if abs(x - sx) < DRAG_MIN_PX and abs(y - sy) < DRAG_MIN_PX and not (
                drag.get("rect") or drag.get("delta")):
            return
        if drag.get("gesture") is not None:
            drag["gesture"].set_state(Gtk.EventSequenceState.CLAIMED)
        if drag["mode"] == "move":
            box = self._selected_bounds()
            if box is None:
                return
            page = self.document.doc[drag["index"]]
            drag["delta"] = fb.clamp_move(box, point.x - drag["start"].x, point.y - drag["start"].y,
                                          self._page_rect(page))
        else:
            rect = pymupdf.Rect(drag["start"], point)
            rect.normalize()
            drag["rect"] = rect
        self.window.tools.refresh_overlays()

    # ---- actions -----------------------------------------------------------------------
    def _move(self, dx: float, dy: float) -> None:
        if not self.selected or (not dx and not dy):
            self._changed()
            return
        index, xref = self.selected
        command = fb.MoveField(index, xref, dx, dy)
        self.window.run_command(command)
        self._changed()

    def nudge(self, dx: float, dy: float) -> bool:
        """Arrow keys: move the selected field. False when there is nothing to move."""
        box = self._selected_bounds()
        if box is None:
            return False
        page = self.document.doc[self.selected[0]]
        self._move(*fb.clamp_move(box, dx, dy, self._page_rect(page)))
        return True

    def _new_field(self, index: int, rect) -> None:
        kind = self.kind
        page = self.document.doc[index]
        spec = fb.make_spec(kind, "", rect, style=self.default_style)

        def preview(kind: str, n_options: int, style: dict) -> None:
            """Show where the field will land, with the size and look of the chosen type."""
            box = fb.normalize_rect(kind, rect, self._page_rect(page), n_options, self._default_size())
            self._pending = (index, tuple(box), style)
            self.window.tools.refresh_overlays()

        def done(result: dict) -> None:
            self._pending = None
            options = result["options"]
            box = fb.normalize_rect(result["kind"], rect, self._page_rect(page), len(options),
                                    self._default_size())
            result = {**result, "rect": tuple(box)}
            command = fb.AddField(index, result)
            self.window.run_command(command)
            if command.xref is not None:
                self.selected = (index, command.xref)
            self._changed()
        FieldDialog(self.window, spec, None, done, on_change=preview,
                    on_close=self._clear_pending).show()

    def _clear_pending(self) -> None:
        if self._pending is not None:
            self._pending = None
            self.window.tools.refresh_overlays()

    def _default_size(self) -> tuple[float, float] | None:
        d = self.default_size
        return (d["width"], d["height"]) if d["enabled"] else None

    def edit_selected(self) -> None:
        widget = self._selected_widget()
        if widget is None:
            return
        index, xref = self.selected
        page = self.document.doc[index]
        spec = fb.spec_of(page, widget)
        skip = {w.xref for w in fb.group_of(page, widget)}

        def done(result: dict) -> None:
            options = result["options"]
            box = fb.normalize_rect(result["kind"], result["rect"], self._page_rect(page),
                                    len(options)) if result["kind"] == fb.RADIO \
                else pymupdf.Rect(result["rect"])
            result = {**result, "rect": tuple(box)}
            if result == spec:
                return
            command = fb.EditField(index, xref, result)
            self.window.run_command(command)
            self.selected = (index, command.xref)
            self._changed()
        FieldDialog(self.window, spec, skip, done).show()

    def delete_selected(self) -> bool:
        if not self.selected or self._selected_widget() is None:
            return False
        index, xref = self.selected
        self.selected = None
        self.window.run_command(fb.DeleteField(index, xref))
        self._changed()
        return True


class FieldDialog:
    """Label, name, options and flags of a field (creation and editing)."""

    def __init__(self, window, spec: dict, skip: set[int] | None, on_done, on_change=None, on_close=None):
        self.window = window
        self.spec = spec
        self.skip = skip
        self.on_done = on_done
        self.on_change = on_change
        self.on_close = on_close
        self.editing = skip is not None
        self._kinds = list(fb.KINDS)
        self.dialog = Adw.Dialog(title="Modifier le champ" if self.editing else "Nouveau champ",
                                 content_width=420)
        cancel = Gtk.Button(label="Annuler")
        cancel.connect("clicked", lambda *_: self.dialog.close())
        ok = Gtk.Button(label="Valider" if self.editing else "Ajouter", css_classes=["suggested-action"])
        ok.connect("clicked", self._accept)
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        header.pack_start(cancel)
        header.pack_end(ok)

        group = Adw.PreferencesGroup(margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        self.kind = Adw.ComboRow(title="Type")
        self.kind.set_model(Gtk.StringList.new([fb.KINDS[k][0] for k in self._kinds]))
        self.kind.set_selected(self._kinds.index(spec["kind"]))
        self.kind.connect("notify::selected", self._on_kind)
        group.add(self.kind)
        self.label = Adw.EntryRow(title="Libellé")
        self.label.set_text(spec.get("label", ""))
        self.label.connect("entry-activated", self._accept)
        group.add(self.label)
        self.name = Adw.EntryRow(title="Nom technique (automatique si vide)")
        self.name.set_text(spec.get("name", "") if self.editing else "")
        group.add(self.name)
        self.style = StyleEditor(spec["style"], on_change=self._notify)
        self.options_row = Adw.PreferencesGroup(title="Options", description="Une par ligne")
        self.options = Gtk.TextView(top_margin=8, bottom_margin=8, left_margin=8, right_margin=8,
                                    wrap_mode=Gtk.WrapMode.WORD_CHAR, css_classes=["card"])
        self.options.get_buffer().set_text("\n".join(spec.get("options") or fb.DEFAULT_OPTIONS))
        scroller = Gtk.ScrolledWindow(child=self.options, min_content_height=90, max_content_height=180,
                                      propagate_natural_height=True)
        self.options.get_buffer().connect("changed", self._notify)
        self.options_row.add(scroller)
        self.required = Adw.SwitchRow(title="Obligatoire", active=spec.get("required", False))
        self.readonly = Adw.SwitchRow(title="Lecture seule", active=spec.get("readonly", False))
        flags = Adw.PreferencesGroup()
        flags.add(self.required)
        flags.add(self.readonly)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(group)
        body.append(self.options_row)
        body.append(flags)
        body.append(self.style)
        for child in (self.options_row, flags, self.style):
            child.set_margin_start(12)
            child.set_margin_end(12)
            child.set_margin_bottom(12)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        toolbar.set_content(Gtk.ScrolledWindow(child=body, propagate_natural_height=True,
                                               hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.dialog.set_child(toolbar)
        self.dialog.set_default_widget(ok)
        self._on_kind()

    def show(self) -> None:
        builder = self.window.field_builder
        builder.dialog_open = True
        self.dialog.connect("closed", self._on_closed)
        self.dialog.present(self.window)
        self._notify()
        GLib.idle_add(lambda: self.label.grab_focus() and False)

    def _on_closed(self, *_args) -> None:
        self.window.field_builder.dialog_open = False
        if self.on_close:
            self.on_close()

    def _on_kind(self, *_args) -> None:
        kind = self._kinds[self.kind.get_selected()]
        self.options_row.set_visible(kind in fb.WITH_OPTIONS)
        self.style.set_kind(kind)
        self._notify()

    def _notify(self, *_args) -> None:
        if self.on_change:
            kind = self._kinds[self.kind.get_selected()]
            self.on_change(kind, len(self._options(kind)), self.style.get())

    def _options(self, kind: str) -> list[str]:
        if kind not in fb.WITH_OPTIONS:
            return []
        buffer = self.options.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        return [line.strip() for line in text.splitlines() if line.strip()] or list(fb.DEFAULT_OPTIONS)

    def _accept(self, *_args) -> None:
        kind = self._kinds[self.kind.get_selected()]
        label = self.label.get_text().strip()
        options = self._options(kind)
        wanted = self.name.get_text().strip() or label or fb.KINDS[kind][0]
        doc = self.window.document.doc
        if self.editing and wanted == self.spec["name"]:
            name = wanted
        else:
            name = fb.unique_name(doc, wanted, self.skip)
        result = fb.make_spec(kind, name, self.spec["rect"], label=label,
                              required=self.required.get_active(), readonly=self.readonly.get_active(),
                              options=options, style=self.style.get())
        self.dialog.close()
        self.on_done(result)


class FieldPanel(Gtk.Box):
    """Docked panel (right of the document): input types, selected field, display options."""

    WIDTH = 300

    def __init__(self, window, builder: FieldBuilderController):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, width_request=240, vexpand=True)
        self.add_css_class("transcribe-panel")
        self.window = window
        self.builder = builder
        builder.panel = self

        bar = Gtk.Box(spacing=4, css_classes=["tool-strip"])
        bar.append(Gtk.Label(label="Champs de formulaire", css_classes=["heading"], xalign=0))
        bar.append(Gtk.Box(hexpand=True))
        close = Gtk.Button(icon_name="window-close-symbolic", tooltip_text="Quitter l'outil Champ (Échap)",
                           css_classes=["flat"])
        close.connect("clicked", lambda *_: window.select_tool_select())
        bar.append(close)
        self.append(bar)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12,
                       margin_bottom=12, margin_start=12, margin_end=12)
        row = Gtk.Box(spacing=12)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        text.append(Gtk.Label(label="Afficher les libellés", xalign=0))
        text.append(Gtk.Label(label="En filigrane sous les champs, à l'écran seulement : "
                                    "jamais enregistrés dans le PDF.",
                              wrap=True, xalign=0, css_classes=["dim-label", "caption"]))
        row.append(text)
        row.append(Gtk.Switch(valign=Gtk.Align.CENTER, action_name="win.show-field-labels"))
        body.append(row)
        body.append(Gtk.Separator())
        body.append(Gtk.Label(label="Choisissez un type, puis cliquez ou glissez sur la page.",
                              wrap=True, xalign=0, css_classes=["dim-label"]))
        grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, min_children_per_line=2,
                           max_children_per_line=2, row_spacing=4, column_spacing=4,
                           homogeneous=True)
        self.buttons: dict[str, Gtk.ToggleButton] = {}
        group = None
        for kind, (label, _t, _s) in fb.KINDS.items():
            button = Gtk.ToggleButton(tooltip_text=label)
            button.set_child(Adw.ButtonContent(icon_name=ICONS[kind], label=label))
            button.set_group(group)
            group = group or button
            button.connect("toggled", self._on_kind, kind)
            self.buttons[kind] = button
            grid.append(button)
        self.buttons[builder.kind].set_active(True)
        body.append(grid)

        body.append(Gtk.Separator())
        size = builder.default_size
        self.use_size = Gtk.CheckButton(label="Taille par défaut des nouveaux champs", active=size["enabled"],
                                        tooltip_text="Chaque nouveau champ (clic ou glissé) prend "
                                                     "cette taille. Pas rétroactif.")
        self.use_size.connect("toggled", self._on_size)
        body.append(self.use_size)
        self.size_box = Gtk.Box(spacing=8)
        self.spins = {}
        for key, title in (("width", "Largeur"), ("height", "Hauteur")):
            spin = Gtk.SpinButton.new_with_range(0, 2000, 1)
            spin.set_numeric(True)
            spin.set_digits(0)
            spin.set_value(size[key])
            spin.set_width_chars(4)
            spin.set_tooltip_text(f"{title} en points (0 : taille propre au type)")
            spin.connect("value-changed", self._on_size)
            self.spins[key] = spin
            self.size_box.append(Gtk.Label(label=title, css_classes=["dim-label"]))
            self.size_box.append(spin)
        body.append(self.size_box)
        self.size_box.set_sensitive(size["enabled"])
        body.append(Gtk.Separator())
        self.style = StyleEditor(builder.default_style, on_change=self._on_style)
        self.style.set_title("Style par défaut des nouveaux champs")
        self.style.set_description("Appliqué aux prochains champs (pas rétroactif), modifiable "
                                   "ensuite pour chacun.")
        body.append(self.style)


        body.append(Gtk.Separator())
        body.append(Gtk.Label(label="Champ sélectionné", xalign=0, css_classes=["heading"]))
        self.hint = Gtk.Label(label="Cliquez un champ pour le sélectionner : glissez-le ou utilisez "
                                    "les flèches (Maj : par 10). Double-clic : modifier.",
                              wrap=True, xalign=0, css_classes=["dim-label", "caption"])
        body.append(self.hint)
        actions = Gtk.Box(spacing=6)
        self.edit = Gtk.Button(label="Modifier…", sensitive=False)
        self.edit.connect("clicked", lambda *_: builder.edit_selected())
        self.delete = Gtk.Button(label="Supprimer", sensitive=False, css_classes=["destructive-action"],
                                 tooltip_text="Supprime le champ sélectionné (Suppr)")
        self.delete.connect("clicked", lambda *_: builder.delete_selected())
        actions.append(self.edit)
        actions.append(self.delete)
        body.append(actions)

        self.append(Gtk.ScrolledWindow(child=body, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER))

    def _on_kind(self, button, kind) -> None:
        if button.get_active():
            self.builder.kind = kind

    def _on_style(self, style: dict) -> None:
        self.builder.default_style = style

    def _on_size(self, *_args) -> None:
        size = self.builder.default_size
        size["enabled"] = self.use_size.get_active()
        for key, spin in self.spins.items():
            size[key] = int(spin.get_value())
        self.size_box.set_sensitive(size["enabled"])

    def sync_selection(self) -> None:
        has = self.builder.selected is not None and self.builder._selected_widget() is not None
        self.edit.set_sensitive(has)
        self.delete.set_sensitive(has)

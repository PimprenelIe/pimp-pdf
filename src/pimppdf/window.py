# SPDX-License-Identifier: AGPL-3.0-or-later
"""Main window."""

from __future__ import annotations

import os
import traceback

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import APP_NAME, clipboard, debug
from .commands import DeletePages, InsertPages, RotatePages
from .compress_dialog import CompressDialog
from .document import PdfDocument
from .footer import Footer
from .form_layer import FormLayer
from .page_view import PageView
from .crop import CropBar, CropController
from .form_builder_ui import BIG_STEP, STEP, FieldBuilderController, FieldPanel
from .svg_overlay import SvgLayer, SvgOverlayDialog
from .signature import SignatureController, SignBar, SignMenuButton
from .printing import print_document
from .ruler import CmRuler
from .production import GrayscaleDialog, MarksDialog, PreflightDialog, TranscribePanel
from .thumbnails import ThumbnailSidebar
from .tools import CROP, FIELD, HIGHLIGHT, SELECT, SIGN, TEXT, TextStyleBar, ToolController, _swatch, color_menu

DEFAULT_ZOOM = 1.25  # zoom applied when a document is opened


def pdf_filter() -> Gio.ListStore:
    flt = Gtk.FileFilter(name="Documents PDF")
    flt.add_mime_type("application/pdf")
    flt.add_suffix("pdf")
    store = Gio.ListStore.new(Gtk.FileFilter)
    store.append(flt)
    return store


class PimpPdfWindow(Adw.ApplicationWindow):
    __gtype_name__ = "PimpPdfWindow"

    def __init__(self, app: Adw.Application):
        super().__init__(application=app, default_width=1200, default_height=860,
                         title=APP_NAME)
        self.document: PdfDocument | None = None
        self._force_close = False

        # ---- header ------------------------------------------------------
        header = Adw.HeaderBar()
        self.title_widget = Adw.WindowTitle(title=APP_NAME)
        header.set_title_widget(self.title_widget)

        self.sidebar_button = Gtk.ToggleButton(icon_name="sidebar-show-symbolic", active=True,
                                               tooltip_text="Vignettes (F9)")
        header.pack_start(self.sidebar_button)
        open_button = Gtk.Button(icon_name="document-open-symbolic",
                                 tooltip_text="Ouvrir (Ctrl+O)", action_name="win.open")
        header.pack_start(open_button)

        menu = Gio.Menu()
        section = Gio.Menu()
        section.append("Nouvelle fenêtre", "app.new-window")
        section.append("Enregistrer", "win.save")
        section.append("Enregistrer sous…", "win.save-as")
        section.append("Imprimer…", "win.print")
        menu.append_section(None, section)
        section = Gio.Menu()
        section.append("Afficher les libellés des champs", "win.show-field-labels")
        menu.append_section(None, section)
        section = Gio.Menu()
        section.append("Raccourcis clavier", "app.shortcuts")
        section.append(f"À propos de {APP_NAME}", "app.about")
        menu.append_section(None, section)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       primary=True, tooltip_text="Menu principal"))

        zoom_box = Gtk.Box(css_classes=["linked"])
        zoom_box.append(Gtk.Button(icon_name="zoom-out-symbolic", action_name="win.zoom-out",
                                   tooltip_text="Zoom arrière (Ctrl+-)"))
        self.zoom_button = Gtk.MenuButton(label="125 %", tooltip_text="Niveau de zoom")
        zmenu = Gio.Menu()
        zmenu.append("Ajuster à la largeur", "win.zoom-fit-width")
        zmenu.append("Page entière", "win.zoom-fit-page")
        zmenu.append("Taille réelle (100 %)", "win.zoom-reset")
        self.zoom_button.set_menu_model(zmenu)
        zoom_box.append(self.zoom_button)
        zoom_box.append(Gtk.Button(icon_name="zoom-in-symbolic", action_name="win.zoom-in",
                                   tooltip_text="Zoom avant (Ctrl++)"))
        header.pack_end(zoom_box)

        # ---- tool strip (thin bar under the header) ------------------------
        self.tool_strip = Gtk.Box(spacing=4, css_classes=["tool-strip"])

        def strip_button(icon, label, tip, action=None, toggle=False):
            cls = Gtk.ToggleButton if toggle else Gtk.Button
            button = cls(tooltip_text=tip, css_classes=["flat"])
            if action:
                button.set_action_name(action)
            button.set_child(Adw.ButtonContent(icon_name=icon, label=label))
            return button

        # tools: selection / free text / highlight (+ colour)
        tools = Gtk.Box(css_classes=["linked"])
        self.tool_buttons = {}
        group = None
        for tool, icon, label, tip in (
                (SELECT, "edit-select-symbolic", "Sélection", "Sélection et formulaires (Échap)"),
                (TEXT, "insert-text-symbolic", "Texte", "Ajouter du texte"),
                (HIGHLIGHT, "format-text-underline-symbolic", "Surligner", "Surligner du texte"),
                (CROP, "pimppdf-crop-symbolic", "Recadrer", "Recadrer la page (zone visible)")):
            button = strip_button(icon, label, tip, toggle=True)
            button.set_group(group)
            group = group or button
            button.connect("toggled", self._on_tool_toggled, tool)
            self.tool_buttons[tool] = button
            tools.append(button)
        # signature placement is a tool too, chosen from the “Signer” menu (no own button)
        sign_toggle = Gtk.ToggleButton(visible=False)
        sign_toggle.set_group(group)
        sign_toggle.connect("toggled", self._on_tool_toggled, SIGN)
        self.tool_buttons[SIGN] = sign_toggle
        tools.append(sign_toggle)
        self.tool_buttons[SELECT].set_active(True)
        self.color_button = Gtk.MenuButton(tooltip_text="Couleur du surlignage", css_classes=["flat"])
        tools.append(self.color_button)
        self.tool_strip.append(tools)

        rotate = Gtk.Box(css_classes=["linked"])
        for icon, tip, action in (("object-rotate-left-symbolic", "Pivoter à gauche (Ctrl+L)", "win.rotate-left"),
                                  ("object-rotate-right-symbolic", "Pivoter à droite (Ctrl+R)", "win.rotate-right")):
            rotate.append(Gtk.Button(icon_name=icon, tooltip_text=tip, action_name=action,
                                     css_classes=["flat"]))
        self.tool_strip.append(rotate)

        self.tool_strip.append(Gtk.Box(hexpand=True))
        # the field tool opens a panel on the right, so its button sits on the right too
        field_button = strip_button("list-add-symbolic", "Champ", "Créer des champs de formulaire (panneau à droite)",
                                    toggle=True)
        field_button.set_group(group)
        field_button.connect("toggled", self._on_tool_toggled, FIELD)
        self.tool_buttons[FIELD] = field_button
        self.tool_strip.append(field_button)

        self.sign_menu = SignMenuButton(self)
        self.tool_strip.append(self.sign_menu)
        self.tool_strip.append(strip_button("image-x-generic-symbolic", "Calque SVG",
                                            "Superposer un SVG aux pages (affichage seulement)",
                                            "win.svg-overlay"))
        self.tool_strip.append(strip_button("format-text-plaintext-symbolic", "Transcription",
                                            "Transcrire en Markdown (Ctrl+Maj+M)", "win.transcribe"))
        prod_menu = Gio.Menu()
        prod_menu.append("Préparation pour l'imprimeur…", "win.preflight")
        prod_menu.append("Mires et barre de contrôle…", "win.marks")
        prod_menu.append("Afficher marges et fond perdu", "win.show-guides")
        print_button = Gtk.MenuButton(menu_model=prod_menu, tooltip_text="Impression professionnelle",
                                      css_classes=["flat"])
        print_button.set_child(Adw.ButtonContent(icon_name="printer-symbolic", label="Imprimeur"))
        self.tool_strip.append(print_button)
        self.tool_strip.append(strip_button("color-select-symbolic", "N&B",
                                            "Passer en noir et blanc / économiser l'encre", "win.grayscale"))
        self.tool_strip.append(strip_button("folder-download-symbolic", "Réduire",
                                            "Réduire la qualité / la taille du fichier", "win.compress"))

        # ---- body --------------------------------------------------------
        self.view = PageView()
        self.view.connect("current-page-changed", self._on_current_page)
        self.view.connect("zoom-changed", lambda _v, z: self.zoom_button.set_label(f"{round(z * 100)} %"))
        self.ruler = CmRuler(self.view)
        self.tools = ToolController(self)
        self.crop = CropController(self)
        self.crop_bar = CropBar(self.crop)
        self.field_builder = FieldBuilderController(self)
        self.field_panel: FieldPanel | None = None
        self.signer = SignatureController(self)
        self.sign_bar = SignBar(self.signer)
        self.svg_layer = SvgLayer(self.view)
        self.view.layers.append(self.svg_layer)
        self.form_layer = FormLayer(self.view)
        self.view.layers.append(self.form_layer)
        self.view.tool_controller = self.tools
        self.text_bar = TextStyleBar(self.tools)
        self.view.connect("zoom-changed", lambda *_: self.tools.editor and self.tools.editor.apply_style())
        self.color_button.set_child(_swatch(self.tools.highlight_color))
        self.color_button.set_popover(color_menu(self.tools, self._on_highlight_color))

        self.form_banner = Adw.Banner(title="Ce document contient un formulaire : cliquez sur un champ pour le remplir.",
                                      button_label="OK", revealed=False)
        self.form_banner.connect("button-clicked", lambda b: b.set_revealed(False))

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.view.set_vexpand(True)
        content.append(self.form_banner)
        content.append(self.view)
        content.append(self.ruler)

        self.sidebar = ThumbnailSidebar(self.run_command)
        self.sidebar.connect("page-activated", lambda _s, i: self.view.scroll_to_page(i, animate=True))

        # right-hand side: transcription panel (docked) next to the document
        # The pane's end child is a permanent slot: removing a child from a GtkPaned
        # that held the focus leaves it with a dangling “last focus” pointer
        # (Gtk-CRITICAL gtk_widget_compute_point / gtk_paned_set_focus_child).
        self.panel_slot = Gtk.Box(visible=False, orientation=Gtk.Orientation.VERTICAL)
        self.paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, start_child=content,
                               end_child=self.panel_slot,
                               resize_start_child=True, shrink_start_child=False,
                               resize_end_child=False, shrink_end_child=False)
        self.transcription: TranscribePanel | None = None

        self.split = Adw.OverlaySplitView(sidebar=self.sidebar, content=self.paned,
                                          show_sidebar=True, min_sidebar_width=170,
                                          max_sidebar_width=240, sidebar_width_fraction=0.18)
        self.split.bind_property("show-sidebar", self.sidebar_button, "active",
                                 1 | 2)  # SYNC_CREATE | BIDIRECTIONAL

        self.empty = Adw.StatusPage(icon_name="x-office-document-symbolic",
                                    title="Aucun document",
                                    description="Ouvrez un PDF ou glissez-le ici.")
        open_big = Gtk.Button(label="Ouvrir un PDF…", action_name="win.open",
                              halign=Gtk.Align.CENTER, css_classes=["pill", "suggested-action"])
        self.empty.set_child(open_big)

        self.stack = Gtk.Stack()
        self.stack.add_named(self.empty, "empty")
        self.stack.add_named(self.split, "document")

        self.footer = Footer()
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        toolbar.add_top_bar(self.tool_strip)
        toolbar.add_top_bar(self.text_bar)
        toolbar.add_top_bar(self.crop_bar)
        toolbar.add_top_bar(self.sign_bar)
        toolbar.set_content(self.stack)
        toolbar.add_bottom_bar(self.footer)
        self.footer.set_visible(False)

        self.toasts = Adw.ToastOverlay(child=toolbar)
        self.set_content(self.toasts)

        self._setup_actions()
        self._setup_shortcuts()
        self._setup_file_drop()
        self.connect("close-request", self._on_close_request)
        self._update_state()

    # ---- helpers ---------------------------------------------------------
    def toast(self, text: str, undo: bool = False) -> None:
        toast = Adw.Toast(title=text, timeout=5 if undo else 2)
        if undo:
            toast.set_button_label("Annuler")
            toast.set_action_name("win.undo")
        self.toasts.add_toast(toast)

    def error(self, heading: str, body: str) -> None:
        dialog = Adw.AlertDialog(heading=heading, body=body)
        dialog.add_response("ok", "OK")
        dialog.present(self)

    def run_command(self, command) -> None:
        if not self.document:
            return
        try:
            self.document.history.push(command)
        except Exception as exc:  # noqa: BLE001
            debug.log("command failed:", type(command).__name__, traceback.format_exc())
            self.error("Opération impossible", str(exc))

    # ---- document lifecycle ---------------------------------------------
    @property
    def is_empty(self) -> bool:
        return self.document is None

    def load_file(self, path: str) -> None:
        try:
            document = PdfDocument.open(path)
        except Exception as exc:  # noqa: BLE001
            self.error("Impossible d'ouvrir le fichier", f"{path}\n\n{exc}")
            return
        self.set_document(document)
        Gtk.RecentManager.get_default().add_item(Gio.File.new_for_path(path).get_uri())

    def set_document(self, document: PdfDocument | None) -> None:
        if self.document:
            self.document.disconnect(self._on_document_changed)
        if self.tools.editor:
            self.tools.editor.close()
            self.tools.editor = None
        self.tools.selected = self.tools.text_selection = None
        if self.tools.tool in (CROP, SIGN):
            self.tool_buttons[SELECT].set_active(True)
        self.document = document
        if document:
            document.connect(self._on_document_changed)
        self.view.set_document(document)
        self.sidebar.set_document(document)
        self.footer.set_document(document)
        self.stack.set_visible_child_name("document" if document else "empty")
        self.form_banner.set_revealed(bool(document and document.doc.is_form_pdf))
        self.tool_strip.set_visible(document is not None)
        self._update_state()
        if self.svg_layer.svg is not None:
            try:
                self.svg_layer.update_mapping()
            except ValueError:
                pass
        if document:
            GLib.idle_add(lambda: self.view.set_zoom(DEFAULT_ZOOM) and False)

    # ---- transcription panel ------------------------------------------------
    def toggle_transcription(self) -> None:
        if self.tools.tool == FIELD:
            self.select_tool_select()  # the field panel leaves the shared slot
        panel = self.transcription
        if panel is None:
            panel = self.transcription = TranscribePanel(self)
        if panel.external is not None:
            panel.external.present()
        elif panel.get_parent() is not None:
            self.hide_transcription()
        else:
            self.dock_transcription(panel)

    def dock_transcription(self, panel: TranscribePanel) -> None:
        self.panel_slot.append(panel)
        self.panel_slot.set_visible(True)
        width = self.paned.get_width()
        if width > 0:
            self.paned.set_position(max(width - panel.WIDTH, width // 2))
        panel.refresh()

    def undock_transcription(self, panel: TranscribePanel, keep_focus: bool = False) -> None:
        if panel.get_parent() is self.panel_slot:
            if not keep_focus and panel._has_focus_within(self):
                self.view.grab_focus()  # never remove the focused widget from the pane
            self.panel_slot.set_visible(False)
            self.panel_slot.remove(panel)

    def hide_transcription(self) -> None:
        panel = self.transcription
        if panel is None:
            return
        if panel.external is not None:
            panel.set_detached(False)
        self.undock_transcription(panel)

    def _on_document_changed(self) -> None:
        self.view.rebuild()
        if self.svg_layer.svg is not None:
            try:
                self.svg_layer.update_mapping()  # page count may have changed
            except ValueError:
                pass
        if self.transcription:
            self.transcription.refresh_later()
        self.tools.document_changed()
        self.sidebar.rebuild()
        self.footer.refresh()
        self._update_state()

    def _on_current_page(self, _view, index: int) -> None:
        self.footer.set_page(index)
        self.sidebar.show_page(index)

    def _update_state(self) -> None:
        d = self.document
        if d:
            mark = "• " if d.is_modified else ""
            self.title_widget.set_title(mark + d.file_name)
            self.title_widget.set_subtitle(os.path.dirname(d.path) if d.path else "")
            self.set_title(f"{mark}{d.file_name} — {APP_NAME}")
        else:
            self.title_widget.set_title(APP_NAME)
            self.title_widget.set_subtitle("")
            self.set_title(APP_NAME)
        has = d is not None
        for name in ("save", "save-as", "print", "compress", "zoom-in", "zoom-out", "zoom-reset",
                     "zoom-fit-width", "zoom-fit-page", "copy", "paste", "delete",
                     "transcribe", "grayscale", "preflight", "marks", "show-guides", "tool",
                     "rotate-left", "rotate-right", "svg-overlay"):
            self.lookup_action(name).set_enabled(has)
        self._update_crop_action()
        self.lookup_action("undo").set_enabled(has and d.history.can_undo)
        self.lookup_action("redo").set_enabled(has and d.history.can_redo)

    # ---- actions ---------------------------------------------------------
    def _add(self, name: str, callback) -> None:
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *_: callback())
        self.add_action(action)

    def _setup_actions(self) -> None:
        self._add("open", self.open_dialog)
        self._add("save", self.save)
        self._add("save-as", self.save_as)
        self._add("print", self.print)
        self._add("undo", lambda: self.document and self.document.history.undo())
        self._add("redo", lambda: self.document and self.document.history.redo())
        self._add("copy", self.copy_pages)
        self._add("paste", self.paste_pages)
        self._add("delete", self.delete_pages)
        self._add("zoom-in", self.view.zoom_in)
        self._add("zoom-out", self.view.zoom_out)
        self._add("zoom-reset", lambda: self.view.animate_zoom(1.0))
        self._add("zoom-fit-width", self.view.zoom_fit_width)
        self._add("zoom-fit-page", self.view.zoom_fit_page)
        self._add("toggle-sidebar", lambda: self.split.set_show_sidebar(not self.split.get_show_sidebar()))
        self._add("compress", self.compress)
        self._add("close", self.close)
        self._add("transcribe", self.toggle_transcription)
        self._add("svg-overlay", lambda: SvgOverlayDialog(self, self.svg_layer).present(self))
        self._add("rotate-left", lambda: self.rotate_pages(-90))
        self._add("rotate-right", lambda: self.rotate_pages(90))
        self._add("confirm", self._confirm)
        self._add("grayscale", lambda: GrayscaleDialog(self).present(self))
        self._add("preflight", lambda: PreflightDialog(self).present(self))
        self._add("marks", lambda: MarksDialog(self).present(self))
        self._add("tool", lambda: self.tools.escape() or self.tool_buttons[SELECT].set_active(True))
        guides = Gio.SimpleAction.new_stateful("show-guides", None, GLib.Variant.new_boolean(False))

        def toggle_guides(action, _param):
            value = not action.get_state().get_boolean()
            action.set_state(GLib.Variant.new_boolean(value))
            self.view.guides["show"] = value
            self.view.redraw()
        guides.connect("activate", toggle_guides)
        self.add_action(guides)
        labels = Gio.SimpleAction.new_stateful("show-field-labels", None, GLib.Variant.new_boolean(False))

        def toggle_labels(action, _param):
            value = not action.get_state().get_boolean()
            action.set_state(GLib.Variant.new_boolean(value))
            self.view.show_field_labels = value
            self.view.redraw()
        labels.connect("activate", toggle_labels)
        self.add_action(labels)

    # ---- tools -------------------------------------------------------------
    def _on_tool_toggled(self, button, tool) -> None:
        if button.get_active() and hasattr(self, "tools"):
            self.tools.set_tool(tool)
            self._update_crop_action()
            if tool == FIELD:
                self.show_field_panel()
            else:
                self.hide_field_panel()
            self.update_field_actions()

    def select_tool_select(self) -> None:
        self.tool_buttons[SELECT].set_active(True)

    # ---- field panel (docked on the right, shares the slot of the transcription) ---------
    def show_field_panel(self) -> None:
        if self.field_panel is None:
            self.field_panel = FieldPanel(self, self.field_builder)
        if self.field_panel.get_parent() is not None:
            return
        if self.transcription is not None:
            self.hide_transcription()
        self.panel_slot.append(self.field_panel)
        self.panel_slot.set_visible(True)
        width = self.paned.get_width()
        if width > 0:
            self.paned.set_position(max(width - self.field_panel.WIDTH, width // 2))

    def hide_field_panel(self) -> None:
        panel = self.field_panel
        if panel is None or panel.get_parent() is not self.panel_slot:
            return
        self.view.grab_focus()  # never remove the focused widget from the pane
        self.panel_slot.set_visible(False)
        self.panel_slot.remove(panel)

    def update_field_actions(self) -> None:
        """Arrow keys move the selected field only in field mode (else they scroll)."""
        self._field_keys = (self.document is not None and self.tools.tool == FIELD
                            and self.field_builder.selected is not None)

    def _update_crop_action(self) -> None:
        # Enter confirms a crop / a signature; with other tools the key passes through
        action = self.lookup_action("confirm")
        if action is not None:
            action.set_enabled(self.document is not None and self.tools.tool in (CROP, SIGN))

    def _confirm(self) -> None:
        if self.tools.tool == CROP:
            self.crop.apply(self.crop_bar.scope.get_selected())
        elif self.tools.tool == SIGN:
            self.signer.apply()

    def select_tool(self, tool: str) -> None:
        self.tool_buttons[tool].set_active(True)

    def _on_highlight_color(self, rgb) -> None:
        self.color_button.set_child(_swatch(rgb))
        self.tool_buttons[HIGHLIGHT].set_active(True)

    def _setup_shortcuts(self) -> None:
        """Editing shortcuts live on a bubble-phase controller so text entries
        (page renaming) keep their own Ctrl+Z / Ctrl+C / Delete."""
        controller = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.BUBBLE)
        for accel, action in (("<Control>z", "win.undo"), ("<Control><Shift>z", "win.redo"),
                              ("<Control>y", "win.redo"), ("<Control>c", "win.copy"),
                              ("<Control>v", "win.paste"), ("Delete", "win.delete"),
                              ("Escape", "win.tool"),
                              ("Return", "win.confirm"), ("KP_Enter", "win.confirm"),
                              ("KP_Delete", "win.delete")):
            controller.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(accel),
                                                     Gtk.NamedAction.new(action)))
        self.add_controller(controller)
        # arrow keys move the selected field; capture phase so the page view does not scroll
        self._field_keys = False
        arrows = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        for key, (dx, dy) in (("Left", (-1, 0)), ("Right", (1, 0)), ("Up", (0, -1)), ("Down", (0, 1))):
            for mods, step in (("", STEP), ("<Shift>", BIG_STEP)):
                def move(_widget, _args, dx=dx, dy=dy, step=step):
                    focus = self.get_focus()
                    if not self._field_keys or isinstance(focus, (Gtk.Editable, Gtk.TextView)) \
                            or self.field_builder.dialog_open:
                        return False
                    return self.field_builder.nudge(dx * step, dy * step)
                arrows.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(mods + key),
                                                     Gtk.CallbackAction.new(move)))
        self.add_controller(arrows)

    def _setup_file_drop(self) -> None:
        target = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)

        def on_drop(_t, value, _x, _y):
            paths = [f.get_path() for f in value.get_files() if f.get_path()]
            app = self.get_application()
            for i, path in enumerate(paths):
                if i == 0 and self.is_empty:
                    self.load_file(path)
                else:
                    app.open_in_new_window(path)
            return True
        target.connect("drop", on_drop)
        self.add_controller(target)

    # ---- file operations -------------------------------------------------
    def open_dialog(self) -> None:
        dialog = Gtk.FileDialog(title="Ouvrir un PDF", filters=pdf_filter())

        def done(dlg, result):
            try:
                files = dlg.open_multiple_finish(result)
            except GLib.Error:
                return
            app = self.get_application()
            for i in range(files.get_n_items()):
                path = files.get_item(i).get_path()
                if i == 0 and self.is_empty:
                    self.load_file(path)
                else:
                    app.open_in_new_window(path)
        dialog.open_multiple(self, None, done)

    def save(self, then=None) -> None:
        if not self.document:
            return
        if not self.document.path:
            self.save_as(then)
            return
        self._write(self.document.path, then)

    def save_as(self, then=None) -> None:
        if not self.document:
            return
        dialog = Gtk.FileDialog(title="Enregistrer sous", filters=pdf_filter(),
                                initial_name=self.document.file_name)
        if self.document.path:
            dialog.set_initial_folder(Gio.File.new_for_path(os.path.dirname(self.document.path)))

        def done(dlg, result):
            try:
                path = dlg.save_finish(result).get_path()
            except GLib.Error:
                return
            if not path.lower().endswith(".pdf"):
                path += ".pdf"
            self._write(path, then)
        dialog.save(self, None, done)

    def _write(self, path: str, then=None) -> None:
        try:
            self.document.save(path)
        except Exception as exc:  # noqa: BLE001
            self.error("Échec de l'enregistrement", str(exc))
            return
        self.footer.refresh()
        self._update_state()
        self.toast("Enregistré")
        if then:
            then()

    def print(self) -> None:
        if self.document:
            print_document(self, self.document,
                           on_error=lambda msg: self.error("Échec de l'impression", msg))

    def compress(self) -> None:
        if self.document:
            CompressDialog(self.document, self.run_command).present(self)

    # ---- page clipboard --------------------------------------------------
    def _target_pages(self) -> list[int]:
        selected = self.sidebar.selected_indices()
        return selected or ([self.view.current_page] if self.document and self.document.page_count else [])

    def copy_pages(self) -> None:
        text = self.tools.selected_text()
        if text:
            self.get_clipboard().set(text)
            self.toast("Texte copié")
            return
        pages = self._target_pages()
        if not pages:
            return
        debug.log("copy", pages)
        data = self.document.extract_pages(pages)
        clipboard.copy_pages(self.get_clipboard(), data)
        self.toast(f"{len(pages)} page(s) copiée(s)")

    def paste_pages(self) -> None:
        if not self.document:
            return
        pages = self._target_pages()
        at = (max(pages) + 1) if pages else self.document.page_count

        def got(data):
            if not data:
                return
            command = InsertPages(at, data)
            self.run_command(command)
            debug.log("paste at", at, "pages", command.count)
            self.sidebar.select_pages(list(range(at, at + command.count)))
            self.view.scroll_to_page(at, animate=True)
        clipboard.read_clipboard_pages(self.get_clipboard(), got)

    def rotate_pages(self, delta: int) -> None:
        pages = self._target_pages()
        if pages:
            self.run_command(RotatePages(pages, delta))

    def delete_pages(self) -> None:
        if self.tools.delete_selected():
            return
        pages = self._target_pages()
        if not pages:
            return
        if len(pages) >= self.document.page_count:
            self.toast("Impossible de supprimer toutes les pages")
            return
        debug.log("delete", pages)
        self.run_command(DeletePages(pages))
        nxt = min(pages[0], self.document.page_count - 1)
        self.sidebar.select_pages([nxt])
        self.toast(f"{len(pages)} page(s) supprimée(s)", undo=True)

    # ---- closing ---------------------------------------------------------
    def _on_close_request(self, _win) -> bool:
        if self._force_close or not self.document or not self.document.is_modified:
            return False
        dialog = Adw.AlertDialog(heading="Enregistrer les modifications ?",
                                 body=f"« {self.document.file_name} » a été modifié. "
                                      "Les modifications seront perdues si vous ne les enregistrez pas.")
        dialog.add_response("cancel", "Annuler")
        dialog.add_response("discard", "Ne pas enregistrer")
        dialog.add_response("save", "Enregistrer")
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("save")

        def close_now():
            self._force_close = True
            self.close()

        def on_response(_d, response):
            if response == "discard":
                close_now()
            elif response == "save":
                self.save(then=close_now)
        dialog.connect("response", on_response)
        dialog.present(self)
        return True

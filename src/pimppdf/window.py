# SPDX-License-Identifier: AGPL-3.0-or-later
"""Main window."""

from __future__ import annotations

import os

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from . import APP_NAME, clipboard, debug
from .commands import DeletePages, InsertPages
from .compress_dialog import CompressDialog
from .document import PdfDocument
from .footer import Footer
from .page_view import PageView
from .printing import print_document
from .ruler import CmRuler
from .thumbnails import ThumbnailSidebar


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
        section.append("Raccourcis clavier", "app.shortcuts")
        section.append(f"À propos de {APP_NAME}", "app.about")
        menu.append_section(None, section)
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu,
                                       primary=True, tooltip_text="Menu principal"))

        zoom_box = Gtk.Box(css_classes=["linked"])
        zoom_box.append(Gtk.Button(icon_name="zoom-out-symbolic", action_name="win.zoom-out",
                                   tooltip_text="Zoom arrière (Ctrl+-)"))
        self.zoom_button = Gtk.MenuButton(label="100 %", tooltip_text="Niveau de zoom")
        zmenu = Gio.Menu()
        zmenu.append("Ajuster à la largeur", "win.zoom-fit-width")
        zmenu.append("Page entière", "win.zoom-fit-page")
        zmenu.append("Taille réelle (100 %)", "win.zoom-reset")
        self.zoom_button.set_menu_model(zmenu)
        zoom_box.append(self.zoom_button)
        zoom_box.append(Gtk.Button(icon_name="zoom-in-symbolic", action_name="win.zoom-in",
                                   tooltip_text="Zoom avant (Ctrl++)"))
        header.pack_end(zoom_box)

        compress_button = Gtk.Button(tooltip_text="Réduire la qualité / la taille du fichier",
                                     action_name="win.compress")
        compress_button.set_child(Adw.ButtonContent(icon_name="folder-download-symbolic",
                                                    label="Réduire"))
        header.pack_end(compress_button)

        # ---- body --------------------------------------------------------
        self.view = PageView()
        self.view.connect("current-page-changed", self._on_current_page)
        self.view.connect("zoom-changed", lambda _v, z: self.zoom_button.set_label(f"{round(z * 100)} %"))
        self.ruler = CmRuler(self.view)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.view.set_vexpand(True)
        content.append(self.view)
        content.append(self.ruler)

        self.sidebar = ThumbnailSidebar(self.run_command)
        self.sidebar.connect("page-activated", lambda _s, i: self.view.scroll_to_page(i))

        self.split = Adw.OverlaySplitView(sidebar=self.sidebar, content=content,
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
    def toast(self, text: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=text, timeout=2))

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
        self.document = document
        if document:
            document.connect(self._on_document_changed)
        self.view.set_document(document)
        self.sidebar.set_document(document)
        self.footer.set_document(document)
        self.stack.set_visible_child_name("document" if document else "empty")
        self._update_state()
        if document:
            GLib.idle_add(lambda: self.view.zoom_fit_width() and False)

    def _on_document_changed(self) -> None:
        self.view.rebuild()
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
                     "zoom-fit-width", "zoom-fit-page", "copy", "paste", "delete"):
            self.lookup_action(name).set_enabled(has)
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
        self._add("zoom-reset", lambda: self.view.set_zoom(1.0))
        self._add("zoom-fit-width", self.view.zoom_fit_width)
        self._add("zoom-fit-page", self.view.zoom_fit_page)
        self._add("toggle-sidebar", lambda: self.split.set_show_sidebar(not self.split.get_show_sidebar()))
        self._add("compress", self.compress)
        self._add("close", self.close)

    def _setup_shortcuts(self) -> None:
        """Editing shortcuts live on a bubble-phase controller so text entries
        (page renaming) keep their own Ctrl+Z / Ctrl+C / Delete."""
        controller = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.BUBBLE)
        for accel, action in (("<Control>z", "win.undo"), ("<Control><Shift>z", "win.redo"),
                              ("<Control>y", "win.redo"), ("<Control>c", "win.copy"),
                              ("<Control>v", "win.paste"), ("Delete", "win.delete"),
                              ("KP_Delete", "win.delete")):
            controller.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string(accel),
                                                     Gtk.NamedAction.new(action)))
        self.add_controller(controller)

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
            self.view.scroll_to_page(at)
        clipboard.read_clipboard_pages(self.get_clipboard(), got)

    def delete_pages(self) -> None:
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
        self.toast(f"{len(pages)} page(s) supprimée(s) — Ctrl+Z pour annuler")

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

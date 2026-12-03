# SPDX-License-Identifier: AGPL-3.0-or-later
"""Application entry point."""

from __future__ import annotations

import os
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("PangoCairo", "1.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, APP_NAME, VERSION  # noqa: E402
from .window import PimpPdfWindow  # noqa: E402

SHORTCUTS = [
    ("Fichier", [("<Control>o", "Ouvrir"), ("<Control>s", "Enregistrer"),
                 ("<Control><Shift>s", "Enregistrer sous"), ("<Control>p", "Imprimer"),
                 ("<Control>n", "Nouvelle fenêtre"), ("<Control>w", "Fermer la fenêtre"),
                 ("<Control>q", "Quitter")]),
    ("Pages", [("<Control>z", "Annuler"), ("<Control><Shift>z", "Rétablir"),
               ("<Control>c", "Copier les pages sélectionnées"),
               ("<Control>v", "Coller (duplique) après la sélection"),
               ("Delete", "Supprimer les pages sélectionnées"),
               ("<Control>l", "Pivoter à gauche"), ("<Control>r", "Pivoter à droite"),
               ("F9", "Afficher/masquer les vignettes")]),
    ("Affichage", [("<Control>plus", "Zoom avant"), ("<Control>minus", "Zoom arrière"),
                   ("<Control>0", "Taille réelle"), ("<Control>1", "Ajuster à la largeur"),
                   ("<Control>2", "Page entière")]),
    ("Outils", [("Escape", "Revenir à l'outil de sélection"),
                ("<Control><Shift>m", "Transcrire en Markdown"),
                ("<Control>Return", "Valider un texte ajouté"),
                ("Return", "Recadrer (outil Recadrer)")]),
]


class PimpPdfApplication(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)
        GLib.set_application_name(APP_NAME)

    def do_startup(self):
        Adw.Application.do_startup(self)
        self._load_css()
        self._load_icons()
        for name, cb in (("new-window", lambda: self.new_window().present()),
                         ("about", self._about), ("shortcuts", self._shortcuts),
                         ("quit", self._quit)):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, cb=cb: cb())
            self.add_action(action)
        accels = {
            "app.new-window": ["<Control>n"], "app.quit": ["<Control>q"],
            "app.shortcuts": ["<Control>question"],
            "win.open": ["<Control>o"], "win.save": ["<Control>s"],
            "win.save-as": ["<Control><Shift>s"], "win.print": ["<Control>p"],
            "win.close": ["<Control>w"],
            "win.zoom-in": ["<Control>plus", "<Control>equal", "<Control>KP_Add"],
            "win.zoom-out": ["<Control>minus", "<Control>KP_Subtract"],
            "win.zoom-reset": ["<Control>0", "<Control>KP_0"],
            "win.zoom-fit-width": ["<Control>1"], "win.zoom-fit-page": ["<Control>2"],
            "win.toggle-sidebar": ["F9"],
            "win.transcribe": ["<Control><Shift>m"],
            "win.rotate-left": ["<Control>l"], "win.rotate-right": ["<Control>r"],
        }
        for action, keys in accels.items():
            self.set_accels_for_action(action, keys)

    def _load_icons(self):
        """Icons shipped with the app (not every theme has a crop icon)."""
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.IconTheme.get_for_display(display).add_search_path(
                os.path.join(os.path.dirname(__file__), "icons"))

    def _load_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_path(os.path.join(os.path.dirname(__file__), "style.css"))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    def new_window(self) -> PimpPdfWindow:
        return PimpPdfWindow(self)

    def open_in_new_window(self, path: str) -> None:
        win = self.new_window()
        win.load_file(path)
        win.present()

    def do_activate(self):
        win = self.get_active_window() or self.new_window()
        win.present()

    def do_open(self, files, _n_files, _hint):
        for f in files:
            path = f.get_path()
            if not path:
                continue
            empty = next((w for w in self.get_windows()
                          if isinstance(w, PimpPdfWindow) and w.is_empty), None)
            if empty:
                empty.load_file(path)
                empty.present()
            else:
                self.open_in_new_window(path)

    def _about(self):
        about = Adw.AboutDialog(application_name=APP_NAME, application_icon=APP_ID,
                                version=VERSION, developer_name="Nicolas VINCENT",
                                developers=["Nicolas VINCENT <nicolas.vincent@ensem.org>"],
                                copyright="© 2026 Nicolas VINCENT",
                                license_type=Gtk.License.AGPL_3_0,
                                comments="Lire, réorganiser et préparer vos PDF.",
                                website="https://github.com/PimprenelIe/pimp-pdf",
                                issue_url="https://github.com/PimprenelIe/pimp-pdf/issues")
        about.present(self.get_active_window())

    def _shortcuts(self):
        dialog = Adw.ShortcutsDialog()
        for title, items in SHORTCUTS:
            section = Adw.ShortcutsSection(title=title)
            for accel, label in items:
                section.add(Adw.ShortcutsItem(title=label, accelerator=accel))
            dialog.add(section)
        dialog.present(self.get_active_window())

    def _quit(self):
        for win in list(self.get_windows()):
            win.close()

    def do_shutdown(self):
        from .workers import shutdown
        shutdown()
        Adw.Application.do_shutdown(self)


def run(argv: list[str]) -> int:
    return PimpPdfApplication().run(argv)


if __name__ == "__main__":
    sys.exit(run(sys.argv))

# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dialogs: Markdown transcription, black & white, print preflight, marks."""

from __future__ import annotations

import os

from gi.repository import Adw, Gdk, GLib, Gtk

from . import md_edit, prepress, transcribe, workers
from .commands import ReplaceDocument


def _page_list(pages: list[int], limit: int = 12) -> str:
    if not pages:
        return "aucune"
    text = ", ".join(str(p) for p in pages[:limit])
    return text + (f"… (+{len(pages) - limit})" if len(pages) > limit else "")


class _Base(Adw.Dialog):
    """Dialog with a header bar, a busy spinner and an error banner."""

    def __init__(self, window, title: str, width: int = 520, height: int = -1):
        super().__init__(title=title, content_width=width, content_height=height)
        self.window = window
        self.document = window.document
        self.toolbar = Adw.ToolbarView()
        self.header = Adw.HeaderBar()
        self.spinner = Adw.Spinner(visible=False)
        self.header.pack_start(self.spinner)
        self.toolbar.add_top_bar(self.header)
        self.banner = Adw.Banner(revealed=False)
        self.toolbar.add_top_bar(self.banner)
        self.set_child(self.toolbar)
        self._busy = 0

    def busy(self, on: bool) -> None:
        self._busy += 1 if on else -1
        self.spinner.set_visible(self._busy > 0)

    def fail(self, exc: Exception) -> None:
        self.busy(False)
        self.banner.set_title(str(exc).splitlines()[0][:200])
        self.banner.set_revealed(True)

    def run(self, fn, *args, then):
        self.busy(True)
        self.banner.set_revealed(False)

        def done(result):
            self.busy(False)
            then(result)
        workers.run(fn, *args, on_done=done, on_error=self.fail)

    def replace(self, data: bytes, label: str) -> None:
        self.window.run_command(ReplaceDocument(data, label))
        self.document = self.window.document


# ---- Markdown -------------------------------------------------------------
class TranscribePanel(Gtk.Box):
    """Markdown transcription, docked on the right of the window or detached.

    Detached, it lives in its own non-modal window that the user can move
    anywhere (Wayland does not let applications choose window positions).
    """

    WIDTH = 440

    def __init__(self, window):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, width_request=280, vexpand=True)
        self.add_css_class("transcribe-panel")
        self.window = window
        self.external: Adw.Window | None = None
        self._busy = 0
        self._debounce = 0
        self._generation = 0

        bar = Gtk.Box(spacing=4, css_classes=["tool-strip"])
        self.scope = Gtk.DropDown.new_from_strings(["Page courante", "Pages sélectionnées",
                                                    "Tout le document"])
        self.scope.connect("notify::selected", lambda *_: self.refresh())
        bar.append(self.scope)
        self.spinner = Adw.Spinner(visible=False)
        bar.append(self.spinner)
        bar.append(Gtk.Box(hexpand=True))
        copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copier le Markdown",
                          css_classes=["flat"])
        copy.connect("clicked", self._copy)
        bar.append(copy)
        self.apply_button = Gtk.Button(icon_name="document-edit-symbolic", sensitive=False,
                                       tooltip_text="Appliquer mes corrections au PDF "
                                                    "(mode « Page courante ») - bêta : "
                                                    "fonction en cours d'amélioration",
                                       css_classes=["flat"])
        self.apply_button.connect("clicked", self._apply_to_pdf)
        apply_overlay = Gtk.Overlay(child=self.apply_button)
        apply_overlay.add_overlay(Gtk.Label(label="bêta", css_classes=["beta-badge"],
                                            halign=Gtk.Align.END, valign=Gtk.Align.END,
                                            can_target=False))
        bar.append(apply_overlay)
        self.detach_button = Gtk.Button(css_classes=["flat"])
        self.detach_button.connect("clicked", self._on_detach_clicked)
        bar.append(self.detach_button)
        self.close_button = Gtk.Button(icon_name="window-close-symbolic",
                                       tooltip_text="Fermer la transcription", css_classes=["flat"])
        self.close_button.connect("clicked", lambda *_: self.window.hide_transcription())
        bar.append(self.close_button)
        self.append(bar)

        self.banner = Adw.Banner(revealed=False)
        self.append(self.banner)
        self.text = Gtk.TextView(monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                 top_margin=12, bottom_margin=12, left_margin=12, right_margin=12)
        self.text.add_css_class("transcript")
        self.text.get_buffer().connect("changed", lambda *_: self._update_apply())
        self._original: str | None = None       # transcription as computed
        self._original_page: int | None = None  # its page, in “Page courante” mode
        self.append(Gtk.ScrolledWindow(child=self.text, vexpand=True))
        self.append(Gtk.Label(label="En mode « Page courante », la transcription suit la page "
                                    "affichée. Corrigez le texte puis « Appliquer au PDF » "
                                    "(icône crayon) pour modifier la page.",
                              wrap=True, xalign=0, margin_start=12, margin_end=12, margin_top=6,
                              margin_bottom=8, css_classes=["dim-label", "caption"]))
        self._update_detach_button()
        window.view.connect("current-page-changed", self._on_page)

    # ---- placement --------------------------------------------------------
    def _update_detach_button(self) -> None:
        self.close_button.set_visible(self.external is None)  # the window has its own
        if self.external is None:
            self.detach_button.set_icon_name("window-new-symbolic")
            self.detach_button.set_tooltip_text("Ouvrir dans une fenêtre séparée")
        else:
            self.detach_button.set_icon_name("view-dual-symbolic")
            self.detach_button.set_tooltip_text("Ancrer dans la fenêtre principale")

    def _on_detach_clicked(self, button: Gtk.Button) -> None:
        # The button is moved to another window: hide its tooltip first and let the
        # click finish, otherwise GtkTooltip keeps positioning itself against a
        # widget whose window is gone (Gtk-CRITICAL gtk_widget_get_native /
        # gtk_native_get_surface_transform / gtk_widget_compute_point).
        button.set_has_tooltip(False)
        target = self.external is None

        def move():
            self.set_detached(target)
            GLib.timeout_add(600, lambda: button.set_has_tooltip(True) or False)
            return False
        GLib.idle_add(move)

    def set_detached(self, detached: bool) -> None:
        if detached == (self.external is not None):
            return
        if detached:
            self.window.undock_transcription(self, keep_focus=True)
            toolbar = Adw.ToolbarView(content=self)
            toolbar.add_top_bar(Adw.HeaderBar())
            self.external = Adw.Window(title="Transcription Markdown", transient_for=self.window,
                                       modal=False, destroy_with_parent=True,
                                       default_width=max(self.get_width(), 620), default_height=700,
                                       content=toolbar)
            self.external.connect("close-request", self._on_external_close)
            self._update_detach_button()
            self.external.present()
        else:
            external, self.external = self.external, None
            if self._has_focus_within(external):
                external.set_focus(None)  # don't carry a focus pointer into the main window
            external.get_content().set_content(None)
            external.destroy()
            self._update_detach_button()
            self.window.dock_transcription(self)

    def _has_focus_within(self, root: Gtk.Window) -> bool:
        focus = root.get_focus()
        while focus is not None and focus is not self:
            focus = focus.get_parent()
        return focus is self

    def _on_external_close(self, win) -> bool:
        # closing the separate window closes the transcription; next time it opens docked
        win.get_content().set_content(None)
        self.external = None
        self._update_detach_button()
        return False

    @property
    def shown(self) -> bool:
        return self.external is not None or self.get_parent() is not None

    # ---- content ----------------------------------------------------------
    def modified(self) -> bool:
        return self._original is not None and self._text() != self._original

    def _text(self) -> str:
        return self.text.get_buffer().get_property("text")

    def _update_apply(self) -> None:
        self.apply_button.set_sensitive(self.modified() and self._original_page is not None)

    def _on_page(self, *_):
        if self.scope.get_selected() == 0:
            self.refresh_later()

    def refresh_later(self) -> None:
        if not self.shown or self.modified():
            return  # never overwrite corrections the user has not applied yet
        if self._debounce:
            GLib.source_remove(self._debounce)
        self._debounce = GLib.timeout_add(250, self._debounced)

    def _debounced(self):
        self._debounce = 0
        self.refresh()
        return False

    def _pages(self) -> list[int] | None:
        choice = self.scope.get_selected()
        if choice == 0:
            return [self.window.view.current_page]
        if choice == 1:
            return self.window.sidebar.selected_indices() or [self.window.view.current_page]
        return None

    def refresh(self) -> None:
        document = self.window.document
        if document is None or not self.shown:
            return
        self._busy += 1
        self._generation += 1
        generation = self._generation
        self.spinner.set_visible(True)
        self.banner.set_revealed(False)

        pages = self._pages()

        def done(md):
            self._end()
            if generation == self._generation:  # ignore results of stale requests
                self._original = md
                self._original_page = pages[0] if self.scope.get_selected() == 0 else None
                self.text.get_buffer().set_text(md)
                self._update_apply()

        def fail(exc):
            self._end()
            if generation == self._generation:
                self.banner.set_title(str(exc).splitlines()[0][:200])
                self.banner.set_revealed(True)
        workers.run(transcribe.markdown_from_bytes, document.to_bytes(), pages,
                    on_done=done, on_error=fail)

    def _end(self):
        self._busy -= 1
        self.spinner.set_visible(self._busy > 0)

    def _copy(self, _b) -> None:
        self.get_clipboard().set(self.text.get_buffer().get_property("text"))
        self.window.toast("Markdown copié")

    def _apply_to_pdf(self, _b) -> None:
        document = self.window.document
        index = self._original_page
        if document is None or index is None or not self.modified():
            return
        self.apply_button.set_sensitive(False)
        self._busy += 1
        self.spinner.set_visible(True)

        def done(result):
            self._end()
            data, report = result
            if not report["changed"]:
                self.banner.set_title("Aucune modification appliquée : "
                                      + "; ".join(report["warnings"][:2] or ["rien à changer"]))
                self.banner.set_revealed(True)
                self._update_apply()
                return
            self._original = None  # let the refresh replace the text with the new page
            self.window.run_command(ReplaceDocument(data, f"Modifier le texte (page {index + 1})"))
            notes = [w for w in report["warnings"] if not w.startswith("Police")]
            message = f"{report['changed']} ligne(s) réécrite(s) — Ctrl+Z pour annuler"
            if notes:
                self.banner.set_title("Attention : " + "; ".join(notes[:2]))
                self.banner.set_revealed(True)
            self.window.toast(message)
            self.refresh()

        def fail(exc):
            self._end()
            self.banner.set_title(str(exc).splitlines()[0][:200])
            self.banner.set_revealed(True)
            self._update_apply()
        workers.run(md_edit.apply_markdown_edit, document.to_bytes(), index, self._original,
                    self._text(), on_done=done, on_error=fail)


# ---- Black & white ---------------------------------------------------------
class GrayscaleDialog(_Base):
    def __init__(self, window):
        super().__init__(window, "Noir et blanc", 520)
        self.data = self.document.to_bytes()
        self.page = window.view.current_page
        apply = Gtk.Button(label="Appliquer", css_classes=["suggested-action"])
        apply.connect("clicked", self._apply)
        self.header.pack_end(apply)
        self.apply_button = apply

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12,
                      margin_bottom=18, margin_start=18, margin_end=18)
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, height_request=320,
                                   css_classes=["preview-page"])
        box.append(self.picture)
        self.label = Gtk.Label(xalign=0, css_classes=["heading"])
        box.append(self.label)
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 20, 100, 5)
        self.scale.set_value(100)
        self.scale.set_draw_value(False)
        for mark in (25, 50, 75, 100):
            self.scale.add_mark(mark, Gtk.PositionType.BOTTOM, f"{mark} %")
        self.scale.connect("value-changed", lambda *_: self._changed())
        box.append(self.scale)
        info = Gtk.Label(wrap=True, xalign=0, css_classes=["dim-label", "caption"],
                         label="Conversion en niveaux de gris par Ghostscript : le texte et les "
                               "dessins restent vectoriels. Le curseur éclaircit les noirs et les "
                               "gris pour économiser l'encre. Annulable avec Ctrl+Z.")
        box.append(info)
        if self.document.doc.is_form_pdf:
            warn = Gtk.Label(wrap=True, xalign=0, css_classes=["warning", "caption"],
                             label="⚠ Les champs de formulaire peuvent être aplatis par la conversion.")
            box.append(warn)
        self.toolbar.set_content(box)
        self._debounce = None
        self._generation = 0
        self._changed()

    @property
    def ink(self) -> float:
        return self.scale.get_value() / 100

    def _changed(self) -> None:
        self.label.set_text(f"Quantité de noir : {round(self.scale.get_value())} %")
        if self._debounce:
            GLib.source_remove(self._debounce)
        self._debounce = GLib.timeout_add(250, self._preview)

    def _preview(self) -> bool:
        self._debounce = None
        self._generation += 1
        generation = self._generation

        def show(result):
            if generation != self._generation:
                return
            w, h, stride, samples = result
            tex = Gdk.MemoryTexture.new(w, h, Gdk.MemoryFormat.R8G8B8, GLib.Bytes.new(samples), stride)
            self.picture.set_paintable(tex)
        self.run(prepress.grayscale_preview, self.data, self.page, self.ink, then=show)
        return False

    def _apply(self, _b) -> None:
        self.apply_button.set_sensitive(False)
        ink = self.ink

        def done(data):
            self.replace(data, f"Noir et blanc ({round(ink * 100)} % de noir)")
            self.close()
        self.run(prepress.grayscale, self.data, ink, then=done)


# ---- Preflight -------------------------------------------------------------
class PreflightDialog(_Base):
    def __init__(self, window):
        super().__init__(window, "Préparation pour l'imprimeur", 640, 720)
        self.profiles = prepress.cmyk_profiles()
        self.custom_profile: str | None = None
        self.page = Adw.PreferencesPage()
        self.toolbar.set_content(self.page)
        self.groups: list[Adw.PreferencesGroup] = []
        self._build_static()
        self.analyse()

    # --- static controls ---
    def _build_static(self) -> None:
        guides = self.window.view.guides
        # Bleed & margins
        g = Adw.PreferencesGroup(title="Fond perdu et marges",
                                 description="Les repères ne sont affichés que dans l'application.")
        self.show_guides = Adw.SwitchRow(title="Afficher les repères",
                                         subtitle="Bleu : coupe · Rouge : fond perdu · Violet : zone de sécurité",
                                         active=guides["show"])
        self.show_guides.connect("notify::active", self._guides_changed)
        self.bleed = Adw.SpinRow.new_with_range(0, 20, 0.5)
        self.bleed.set_title("Fond perdu (mm)")
        self.bleed.set_value(guides["bleed_mm"])
        self.bleed.connect("notify::value", self._guides_changed)
        self.safety = Adw.SpinRow.new_with_range(0, 30, 0.5)
        self.safety.set_title("Marge de sécurité (mm)")
        self.safety.set_value(guides["safety_mm"])
        self.safety.connect("notify::value", self._guides_changed)
        self.scale_content = Adw.SwitchRow(title="Agrandir le contenu pour couvrir le fond perdu",
                                           subtitle="Utile si le fond touche le bord ; déforme légèrement l'échelle")
        bleed_button = self._action_row("Déclarer le fond perdu dans le PDF",
                                        "Agrandit la page et définit TrimBox / BleedBox", "Appliquer",
                                        self._apply_bleed)
        for row in (self.show_guides, self.bleed, self.safety, self.scale_content, bleed_button):
            g.add(row)
        self.page.add(g)
        self._bleed_group = g

    def _action_row(self, title, subtitle, label, callback) -> Adw.ActionRow:
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        button = Gtk.Button(label=label, valign=Gtk.Align.CENTER)
        button.connect("clicked", lambda *_: callback())
        row.add_suffix(button)
        return row

    def _guides_changed(self, *_):
        guides = self.window.view.guides
        guides["show"] = self.show_guides.get_active()
        guides["bleed_mm"] = self.bleed.get_value()
        guides["safety_mm"] = self.safety.get_value()
        action = self.window.lookup_action("show-guides")
        if action:
            action.set_state(GLib.Variant.new_boolean(guides["show"]))
        self.window.view.redraw()

    # --- analysis-dependent groups ---
    def analyse(self) -> None:
        for g in self.groups:
            self.page.remove(g)
        self.groups = []
        self._add_group(Adw.PreferencesGroup(title="Analyse en cours…"))
        self.run(prepress.analyse, self.document.to_bytes(), 300, then=self._show)

    def _add_group(self, group):
        self.groups.append(group)
        self.page.add(group)

    def _show(self, report: prepress.Report) -> None:
        for g in self.groups:
            self.page.remove(g)
        self.groups = []
        # analysis groups first, the static "bleed" group last
        self.page.remove(self._bleed_group)

        # Fonts
        g = Adw.PreferencesGroup(title="Polices")
        missing = [f for f in report.fonts if not f.embedded]
        g.set_description("✔ Toutes les polices sont incorporées." if report.fonts and not missing
                          else "⚠ Des polices ne sont pas incorporées : l'imprimeur risque une substitution."
                          if missing else "Aucune police (texte entièrement vectorisé ou absent).")
        for f in report.fonts:
            status = ("Incorporée" + (" (sous-ensemble)" if f.subset else "")) if f.embedded else "NON incorporée"
            row = Adw.ActionRow(title=GLib.markup_escape_text(f.name or "(sans nom)"),
                                subtitle=f"{f.type} · {status} · pages {_page_list(f.pages)}")
            icon = Gtk.Image(icon_name="emblem-ok-symbolic" if f.embedded else "dialog-warning-symbolic")
            row.add_prefix(icon)
            g.add(row)
        self._add_group(g)

        # Live text
        g = Adw.PreferencesGroup(title="Texte")
        if report.text_pages:
            g.set_description(f"Texte non vectorisé (encore éditable) sur les pages {_page_list(report.text_pages)}.")
            g.add(self._action_row("Vectoriser le texte",
                                   "Transforme le texte en tracés : plus de dépendance aux polices, "
                                   "mais le texte n'est plus sélectionnable", "Vectoriser",
                                   self._outline))
        else:
            g.set_description("✔ Aucun texte vivant : tout est vectorisé.")
        self._add_group(g)

        # Colours
        g = Adw.PreferencesGroup(title="Couleurs")
        if report.color_spaces:
            g.set_description(" · ".join(f"{name} : pages {_page_list(pages, 6)}"
                                         for name, pages in sorted(report.color_spaces.items())))
        names = [label for label, _p in self.profiles] + ["Autre profil ICC…"]
        self.profile_row = Adw.ComboRow(title="Profil CMJN de sortie",
                                        model=Gtk.StringList.new(names))
        self.profile_row.connect("notify::selected", self._profile_selected)
        g.add(self.profile_row)
        g.add(self._action_row("Convertir en CMJN", "Conversion de toutes les couleurs (Ghostscript)",
                               "Convertir", self._cmyk))
        self._add_group(g)

        # Black
        g = Adw.PreferencesGroup(title="Noir et encrage")
        over = report.tac_over
        tac = f"Encrage maximal mesuré : {round(report.tac_max)} %"
        if over:
            tac += f" — au-dessus de 300 % sur les pages {_page_list(sorted(over))}"
        g.set_description(tac + ". (La limite dépend du papier : 300 % couché, 260–280 % non couché.)")
        self.pure_k = Adw.SwitchRow(title="Texte noir en 100 % noir (K)",
                                    subtitle="Évite le repérage de quatre couleurs sur le texte",
                                    active=True)
        self.rich_black = Adw.SwitchRow(title="Aplats noirs en noir riche",
                                        subtitle="C40 M30 J30 N100 pour les grandes surfaces")
        g.add(self.pure_k)
        g.add(self.rich_black)
        has_cmyk = "CMYK" in report.color_spaces
        g.add(self._action_row("Appliquer le traitement du noir",
                               "Nécessite un document en CMJN" if not has_cmyk else
                               "Modifie les couleurs quasi noires", "Appliquer", self._blacks))
        self._add_group(g)

        self.page.add(self._bleed_group)

    def _profile_selected(self, row, _p) -> None:
        if row.get_selected() == len(self.profiles):
            dialog = Gtk.FileDialog(title="Choisir un profil ICC CMJN")

            def done(dlg, result):
                try:
                    self.custom_profile = dlg.open_finish(result).get_path()
                    row.set_subtitle(os.path.basename(self.custom_profile))
                except GLib.Error:
                    row.set_selected(0)
            dialog.open(self.window, None, done)

    def _profile(self) -> str | None:
        i = self.profile_row.get_selected()
        if i < len(self.profiles):
            return self.profiles[i][1]
        return self.custom_profile

    def _then_reanalyse(self, label):
        def done(data):
            self.replace(data, label)
            self.window.toast(label)
            self.analyse()
        return done

    def _outline(self) -> None:
        self.run(prepress.outline_text, self.document.to_bytes(), then=self._then_reanalyse("Texte vectorisé"))

    def _cmyk(self) -> None:
        self.run(prepress.to_cmyk, self.document.to_bytes(), self._profile(),
                 then=self._then_reanalyse("Converti en CMJN"))

    def _blacks(self) -> None:
        self.run(prepress.apply_blacks, self.document.to_bytes(), self.pure_k.get_active(),
                 self.rich_black.get_active(), then=self._then_reanalyse("Noirs ajustés"))

    def _apply_bleed(self) -> None:
        self.run(prepress.set_bleed, self.document.to_bytes(), self.bleed.get_value(),
                 self.scale_content.get_active(), then=self._then_reanalyse("Fond perdu ajouté"))


# ---- Marks -------------------------------------------------------------------
class MarksDialog(_Base):
    def __init__(self, window):
        super().__init__(window, "Mires et barre de contrôle", 520, 600)
        apply = Gtk.Button(label="Ajouter", css_classes=["suggested-action"])
        apply.connect("clicked", self._apply)
        self.header.pack_end(apply)
        page = Adw.PreferencesPage()
        g = Adw.PreferencesGroup(description="Agrandit chaque page autour du format fini et y dessine "
                                             "les repères. Le format fini est conservé en TrimBox. "
                                             "Annulable avec Ctrl+Z.")
        self.crop = Adw.SwitchRow(title="Traits de coupe", active=True)
        self.registration = Adw.SwitchRow(title="Mires de repérage",
                                          subtitle="Au milieu de chaque côté : superposez recto et verso "
                                                   "à la lumière pour vérifier le centrage",
                                          active=True)
        self.bar = Adw.SpinRow.new_with_range(0, 40, 1)
        self.bar.set_title("Barre de mesure (cm)")
        self.bar.set_subtitle("Horizontale et verticale, pour contrôler l'échelle d'impression (0 = aucune)")
        self.bar.set_value(10)
        self.color_bar = Adw.SwitchRow(title="Gamme de couleurs CMJN")
        self.label = Adw.SwitchRow(title="Nom du fichier et numéro de page", active=True)
        self.bleed = Adw.SpinRow.new_with_range(0, 20, 0.5)
        self.bleed.set_title("Fond perdu (mm)")
        self.bleed.set_subtitle("Utilisé si le PDF n'en déclare pas déjà")
        self.bleed.set_value(window.view.guides.get("bleed_mm", 3))
        for row in (self.crop, self.registration, self.bar, self.color_bar, self.label, self.bleed):
            g.add(row)
        page.add(g)
        self.toolbar.set_content(page)

    def _apply(self, _b) -> None:
        opts = prepress.MarkOptions(crop=self.crop.get_active(),
                                    registration=self.registration.get_active(),
                                    bar_cm=self.bar.get_value(), color_bar=self.color_bar.get_active(),
                                    page_label=self.label.get_active(), bleed_mm=self.bleed.get_value())

        def done(data):
            self.replace(data, "Mires et barre de contrôle")
            self.close()
        self.run(prepress.add_marks, self.document.to_bytes(), opts, self.document.file_name, then=done)

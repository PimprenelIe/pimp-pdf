# SPDX-License-Identifier: AGPL-3.0-or-later
"""Discreet status footer: file size, page info, dimensions, path + copy."""

from __future__ import annotations

import os

from gi.repository import GLib, Gtk

from .document import PdfDocument

CM_PER_PT = 2.54 / 72


def _fmt(value: float) -> str:
    return f"{value:.1f}".replace(".", ",")


def page_image_dpi(document: PdfDocument, index: int) -> int | None:
    """Highest effective resolution of the images placed on a page."""
    best = None
    try:
        infos = document.doc[index].get_image_info()
    except Exception:
        return None
    for info in infos:
        x0, y0, x1, y1 = info.get("bbox", (0, 0, 0, 0))
        w_in, h_in = (x1 - x0) / 72, (y1 - y0) / 72
        if w_in <= 0 or h_in <= 0:
            continue
        dpi = min(info.get("width", 0) / w_in, info.get("height", 0) / h_in)
        best = dpi if best is None else max(best, dpi)
    return round(best) if best else None


class Footer(Gtk.Box):
    __gtype_name__ = "PimpPdfFooter"

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.add_css_class("status-footer")
        self.document: PdfDocument | None = None
        self.page = 0

        def label(tooltip: str) -> Gtk.Label:
            lab = Gtk.Label(xalign=0, tooltip_text=tooltip)
            lab.add_css_class("dim-label")
            self.append(lab)
            return lab

        self.size_label = label("Taille du fichier sur le disque")
        self.page_label = label("Page courante")
        self.dims_label = label("Dimensions de la page")
        self.px_label = label("Dimensions en pixels à 96 ppp")
        self.dpi_label = label("Résolution effective maximale des images de la page")

        self.path_label = Gtk.Label(xalign=1, hexpand=True, selectable=True,
                                    ellipsize=3)  # Pango.EllipsizeMode.END
        self.path_label.add_css_class("dim-label")
        self.append(self.path_label)

        self.copy_button = Gtk.Button(icon_name="edit-copy-symbolic",
                                      tooltip_text="Copier le chemin complet")
        self.copy_button.add_css_class("flat")
        self.copy_button.connect("clicked", self._copy_path)
        self.append(self.copy_button)

    def set_document(self, document: PdfDocument | None) -> None:
        self.document = document
        self.page = 0
        self.refresh()

    def set_page(self, index: int) -> None:
        self.page = index
        self.refresh()

    def refresh(self) -> None:
        d = self.document
        visible = d is not None and d.page_count > 0
        self.set_visible(d is not None)
        if not visible:
            return
        self.page = min(self.page, d.page_count - 1)
        if d.path and os.path.exists(d.path):
            size = GLib.format_size(os.path.getsize(d.path))
            self.size_label.set_text(size + (" (modifié)" if d.is_modified else ""))
        else:
            self.size_label.set_text("Non enregistré")
        self.page_label.set_text(f"Page {self.page + 1} / {d.page_count}")
        rect = d.doc[self.page].rect
        self.dims_label.set_text(f"{_fmt(rect.width * CM_PER_PT)} × {_fmt(rect.height * CM_PER_PT)} cm")
        self.px_label.set_text(f"{round(rect.width * 96 / 72)} × {round(rect.height * 96 / 72)} px")
        dpi = page_image_dpi(d, self.page)
        self.dpi_label.set_text(f"Images : {dpi} ppp" if dpi else "Vectoriel")
        self.path_label.set_text(d.path or "")
        self.path_label.set_tooltip_text(d.path or "")
        self.copy_button.set_sensitive(bool(d.path))

    def _copy_path(self, _button) -> None:
        if self.document and self.document.path:
            self.get_clipboard().set(self.document.path)
            root = self.get_root()
            if hasattr(root, "toast"):
                root.toast("Chemin copié")

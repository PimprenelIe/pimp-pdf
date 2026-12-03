# SPDX-License-Identifier: AGPL-3.0-or-later
"""“Réduire la qualité” dialog with live size estimation (in a worker process)."""

from __future__ import annotations

import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from typing import Callable

from gi.repository import Adw, GLib, Gtk

from . import compress
from .commands import ReplaceDocument
from .document import PdfDocument

_executor: ProcessPoolExecutor | None = None


def executor() -> ProcessPoolExecutor:
    global _executor
    if _executor is None:
        _executor = ProcessPoolExecutor(max_workers=1,
                                        mp_context=multiprocessing.get_context("spawn"))
    return _executor


def shutdown() -> None:
    if _executor is not None:
        _executor.shutdown(wait=False, cancel_futures=True)


class CompressDialog(Adw.Dialog):
    __gtype_name__ = "PimpPdfCompressDialog"

    def __init__(self, document: PdfDocument, run_command: Callable):
        super().__init__(title="Réduire la qualité", content_width=420)
        self.document = document
        self.run_command = run_command
        self.data = document.to_bytes()
        self._generation = 0
        self._debounce: int | None = None

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel = Gtk.Button(label="Annuler")
        cancel.connect("clicked", lambda *_: self.close())
        self.apply_button = Gtk.Button(label="Appliquer", sensitive=False)
        self.apply_button.add_css_class("suggested-action")
        self.apply_button.connect("clicked", self._apply)
        header.pack_start(cancel)
        header.pack_end(self.apply_button)
        toolbar.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                      margin_top=18, margin_bottom=24, margin_start=24, margin_end=24)
        self.quality_label = Gtk.Label(xalign=0)
        self.quality_label.add_css_class("title-4")
        box.append(self.quality_label)

        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 10, 100, 5)
        self.scale.set_value(100)
        self.scale.set_draw_value(False)
        for mark in (25, 50, 75, 100):
            self.scale.add_mark(mark, Gtk.PositionType.BOTTOM, f"{mark} %")
        self.scale.connect("value-changed", self._on_changed)
        box.append(self.scale)

        group = Adw.PreferencesGroup()
        self.current_row = Adw.ActionRow(title="Taille actuelle")
        self.current_row.add_suffix(Gtk.Label(label=GLib.format_size(len(self.data))))
        self.estimate_row = Adw.ActionRow(title="Taille estimée")
        self.estimate_label = Gtk.Label(label=GLib.format_size(len(self.data)))
        self.spinner = Adw.Spinner(visible=False)
        self.estimate_row.add_suffix(self.spinner)
        self.estimate_row.add_suffix(self.estimate_label)
        group.add(self.current_row)
        group.add(self.estimate_row)
        box.append(group)

        hint = Gtk.Label(wrap=True, xalign=0,
                         label="Réduit la résolution et la qualité JPEG des images. "
                               "Le texte et les dessins vectoriels ne sont pas modifiés. "
                               "Annulable avec Ctrl+Z.")
        hint.add_css_class("dim-label")
        hint.add_css_class("caption")
        box.append(hint)

        toolbar.set_content(box)
        self.set_child(toolbar)
        self._update_label()

    @property
    def quality(self) -> int:
        return int(round(self.scale.get_value() / 5) * 5)

    def _update_label(self) -> None:
        p = compress.parameters(self.quality)
        detail = "" if self.quality >= 100 else f"  ·  images ≤ {p['dpi_target']} ppp, JPEG {p['quality']}"
        self.quality_label.set_text(f"Qualité : {self.quality} %{detail}")

    def _on_changed(self, _scale) -> None:
        self._update_label()
        self.apply_button.set_sensitive(self.quality < 100)
        if self._debounce:
            GLib.source_remove(self._debounce)
        self._debounce = GLib.timeout_add(300, self._estimate)

    def _estimate(self) -> bool:
        self._debounce = None
        self._generation += 1
        generation, quality = self._generation, self.quality
        if quality >= 100:
            self.spinner.set_visible(False)
            self.estimate_label.set_text(GLib.format_size(len(self.data)))
            return False
        self.spinner.set_visible(True)
        future = executor().submit(compress.estimate, self.data, quality)

        def done(fut):
            def update():
                if generation != self._generation:
                    return False
                self.spinner.set_visible(False)
                try:
                    size, approx = fut.result()
                except Exception as exc:  # noqa: BLE001
                    self.estimate_label.set_text(f"Erreur : {exc}")
                    return False
                gain = 100 - round(size * 100 / max(len(self.data), 1))
                self.estimate_label.set_text(
                    f"{'≈ ' if approx else ''}{GLib.format_size(size)}  (−{max(gain, 0)} %)")
                return False
            GLib.idle_add(update)
        future.add_done_callback(done)
        return False

    def _apply(self, _button) -> None:
        self.apply_button.set_sensitive(False)
        self.scale.set_sensitive(False)
        self.spinner.set_visible(True)
        self.estimate_label.set_text("Compression…")
        future = executor().submit(compress.compress, self.data, self.quality)

        def done(fut):
            def finish():
                try:
                    data = fut.result()
                except Exception as exc:  # noqa: BLE001
                    self.estimate_label.set_text(f"Erreur : {exc}")
                    return False
                if len(data) < len(self.data):
                    self.run_command(ReplaceDocument(data, f"Réduire la qualité ({self.quality} %)"))
                self.close()
                return False
            GLib.idle_add(finish)
        future.add_done_callback(done)

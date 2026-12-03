# SPDX-License-Identifier: AGPL-3.0-or-later
"""Printing: the PDF itself is sent to CUPS (vector quality, no rasterisation)."""

from __future__ import annotations

import os
import tempfile

from gi.repository import Gtk

from .document import PdfDocument

_settings: Gtk.PrintSettings | None = None
_page_setup: Gtk.PageSetup | None = None


def print_document(parent: Gtk.Window, document: PdfDocument, on_error=None) -> None:
    global _settings, _page_setup
    fd, path = tempfile.mkstemp(prefix="pimp-pdf-print-", suffix=".pdf")
    with os.fdopen(fd, "wb") as fh:
        fh.write(document.to_bytes())

    dialog = Gtk.PrintUnixDialog(title=f"Imprimer « {document.file_name} »",
                                 transient_for=parent, modal=True)
    dialog.set_manual_capabilities(
        Gtk.PrintCapabilities.PAGE_SET | Gtk.PrintCapabilities.COPIES
        | Gtk.PrintCapabilities.COLLATE | Gtk.PrintCapabilities.REVERSE
        | Gtk.PrintCapabilities.SCALE | Gtk.PrintCapabilities.NUMBER_UP
        | Gtk.PrintCapabilities.NUMBER_UP_LAYOUT)
    dialog.set_embed_page_setup(True)
    if _settings:
        dialog.set_settings(_settings)
    if _page_setup:
        dialog.set_page_setup(_page_setup)

    def cleanup(*_):
        if os.path.exists(path):
            os.unlink(path)

    def on_response(dlg, response):
        global _settings, _page_setup
        if response != Gtk.ResponseType.OK:
            dlg.destroy()
            cleanup()
            return
        printer = dlg.get_selected_printer()
        _settings = dlg.get_settings()
        _page_setup = dlg.get_page_setup()
        settings = dlg.get_settings()
        dlg.destroy()
        job = Gtk.PrintJob.new(document.file_name, printer, settings, _page_setup)
        try:
            job.set_source_file(path)
        except Exception as exc:  # noqa: BLE001
            cleanup()
            if on_error:
                on_error(str(exc))
            return

        def sent(_job, error):
            cleanup()
            if error and on_error:
                on_error(error.message)
        job.send(sent)

    dialog.connect("response", on_response)
    dialog.present()

# SPDX-License-Identifier: AGPL-3.0-or-later
"""Page transfer between thumbnails, windows and processes.

Pages travel as a small standalone PDF under a private MIME type. Inside the
process we also remember which document/pages a drag started from so a drop
on the same document becomes a move instead of a copy.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from gi.repository import Gdk, Gio, GLib

PAGES_MIME = "application/x-pimppdf-pages"


@dataclass
class LocalDrag:
    document_id: int
    indices: list[int]
    data: bytes


current_drag: LocalDrag | None = None

# Last pages copied in this process. Used when the system clipboard lost our
# content without anything replacing it (some compositors / clipboard managers
# drop private MIME types).
last_copy: bytes | None = None


def copy_pages(clipboard: Gdk.Clipboard, data: bytes) -> None:
    global last_copy
    last_copy = data
    clipboard.set_content(pages_provider(data))


def pages_provider(data: bytes) -> Gdk.ContentProvider:
    return Gdk.ContentProvider.new_for_bytes(PAGES_MIME, GLib.Bytes.new(data))


def read_stream(stream: Gio.InputStream, callback: Callable[[bytes | None], None]) -> None:
    """Read a whole input stream asynchronously."""
    out = Gio.MemoryOutputStream.new_resizable()

    def done(_src, result):
        try:
            out.splice_finish(result)
            callback(out.steal_as_bytes().get_data())
        except GLib.Error:
            callback(None)

    out.splice_async(stream,
                     Gio.OutputStreamSpliceFlags.CLOSE_SOURCE | Gio.OutputStreamSpliceFlags.CLOSE_TARGET,
                     GLib.PRIORITY_DEFAULT, None, done)


def read_clipboard_pages(clipboard: Gdk.Clipboard, callback: Callable[[bytes | None], None]) -> None:
    formats = clipboard.get_formats()
    if not formats.contain_mime_type(PAGES_MIME):
        empty = not formats.get_mime_types() and not formats.get_gtypes()
        callback(last_copy if empty else None)
        return

    def done(_cb, result):
        try:
            stream, _mime = clipboard.read_finish(result)
        except GLib.Error:
            callback(None)
            return
        read_stream(stream, callback)

    clipboard.read_async([PAGES_MIME], GLib.PRIORITY_DEFAULT, None, done)

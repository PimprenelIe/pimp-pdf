# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sidebar of page thumbnails: rename, multi-select, drag & drop between windows."""

from __future__ import annotations

from typing import Callable

from gi.repository import Gdk, GLib, GObject, Graphene, Gtk

from . import clipboard, debug
from .commands import InsertPages, MovePages, RenamePage
from .document import PdfDocument
from .render import Renderer

THUMB_WIDTH = 128


class ThumbImage(Gtk.Widget):
    __gtype_name__ = "PimpPdfThumbImage"

    def __init__(self, width: int, height: int):
        super().__init__(halign=Gtk.Align.CENTER)
        self.w, self.h = width, height
        self.texture: Gdk.Texture | None = None
        self.add_css_class("thumb-image")

    def do_measure(self, orientation, for_size):
        size = self.w if orientation == Gtk.Orientation.HORIZONTAL else self.h
        return size, size, -1, -1

    def do_snapshot(self, snapshot):
        rect = Graphene.Rect().init(0, 0, self.get_width(), self.get_height())
        white = Gdk.RGBA()
        white.parse("white")
        snapshot.append_color(white, rect)
        if self.texture is not None:
            snapshot.append_texture(self.texture, rect)


class ThumbRow(Gtk.ListBoxRow):
    __gtype_name__ = "PimpPdfThumbRow"

    def __init__(self, sidebar: "ThumbnailSidebar", index: int):
        super().__init__()
        self.sidebar = sidebar
        self.index = index
        document = sidebar.document
        rect = document.doc[index].rect
        height = max(1, round(THUMB_WIDTH * rect.height / max(rect.width, 1)))

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4,
                      margin_top=6, margin_bottom=8, margin_start=8, margin_end=8)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE, hhomogeneous=False)
        self.name_label = Gtk.Label(label=document.page_name(index), ellipsize=3,
                                    max_width_chars=18, tooltip_text="Double-clic pour renommer")
        self.name_label.add_css_class("thumb-name")
        self.entry = Gtk.Entry(max_width_chars=16, width_chars=12)
        self.entry.add_css_class("thumb-entry")
        self.stack.add_named(self.name_label, "label")
        self.stack.add_named(self.entry, "entry")
        box.append(self.stack)

        self.image = ThumbImage(THUMB_WIDTH, height)
        box.append(self.image)
        self.set_child(box)

        dbl = Gtk.GestureClick.new()
        dbl.connect("pressed", self._on_label_pressed)
        self.name_label.add_controller(dbl)
        self.entry.connect("activate", lambda *_: self._commit())
        keys = Gtk.EventControllerKey.new()
        keys.connect("key-pressed", self._on_entry_key)
        self.entry.add_controller(keys)
        focus = Gtk.EventControllerFocus.new()
        focus.connect("leave", lambda *_: self._commit())
        self.entry.add_controller(focus)
        self._editing = False

        click = Gtk.GestureClick.new()
        click.set_button(Gdk.BUTTON_PRIMARY)
        click.connect("pressed", lambda g, n, _x, _y: sidebar._on_row_pressed(self, g, n))
        click.connect("released", lambda g, n, _x, _y: sidebar._on_row_released(self, n))
        self.add_controller(click)

        drag = Gtk.DragSource.new()
        drag.set_actions(Gdk.DragAction.COPY | Gdk.DragAction.MOVE)
        drag.connect("prepare", sidebar._on_drag_prepare, self)
        drag.connect("drag-begin", sidebar._on_drag_begin, self)
        drag.connect("drag-end", sidebar._on_drag_end)
        self.add_controller(drag)

    # ---- renaming -------------------------------------------------------
    def _on_label_pressed(self, gesture, n_press, _x, _y):
        if n_press == 2:
            self.start_rename()

    def start_rename(self):
        self._editing = True
        self.entry.set_text(self.sidebar.document.page_name(self.index))
        self.stack.set_visible_child_name("entry")
        self.entry.grab_focus()
        self.entry.select_region(0, -1)

    def _on_entry_key(self, _ctrl, keyval, _code, _state):
        if keyval == Gdk.KEY_Escape:
            self._editing = False
            self.stack.set_visible_child_name("label")
            self.sidebar.listbox.grab_focus()
            return True
        return False

    def _commit(self):
        if not self._editing:
            return
        self._editing = False
        self.stack.set_visible_child_name("label")
        text = self.entry.get_text().strip()
        document = self.sidebar.document
        current = document.names[self.index]
        new = None if (not text or text == f"Page {self.index + 1}") else text
        if new != current:
            GLib.idle_add(lambda: self.sidebar.run(RenamePage(self.index, new)) and False)


class ThumbnailSidebar(Gtk.ScrolledWindow):
    __gtype_name__ = "PimpPdfThumbnailSidebar"
    __gsignals__ = {
        "page-activated": (GObject.SignalFlags.RUN_FIRST, None, (int,)),
    }

    def __init__(self, run_command: Callable):
        super().__init__(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.add_css_class("thumb-sidebar")
        self.document: PdfDocument | None = None
        self.renderer: Renderer | None = None
        self._run_command = run_command
        self.rows: list[ThumbRow] = []
        self._drop_row: ThumbRow | None = None
        # Selection is managed here, not by GtkListBox: in MULTIPLE mode with
        # single-click activation GtkListBox *adds* every clicked row to the
        # selection, which made copy/delete/drag act on stale pages.
        self.selection: set[int] = set()
        self._anchor: int | None = None
        self._pending_single: int | None = None
        self._current: int | None = None

        self.listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.listbox.add_css_class("navigation-sidebar")
        self.listbox.set_activate_on_single_click(False)
        self.listbox.connect("row-activated", self._on_row_activated)
        self.set_child(self.listbox)

        target = Gtk.DropTargetAsync.new(
            Gdk.ContentFormats.new([clipboard.PAGES_MIME]).union(
                Gdk.ContentFormats.new_for_gtype(Gdk.FileList)),
            Gdk.DragAction.COPY | Gdk.DragAction.MOVE)
        target.connect("drag-enter", self._on_drag_motion)
        target.connect("drag-motion", self._on_drag_motion)
        target.connect("drag-leave", lambda *_: self._set_drop_indicator(None, False))
        target.connect("drop", self._on_drop)
        self.listbox.add_controller(target)

    def run(self, command) -> None:
        self._run_command(command)

    # ---- model sync -----------------------------------------------------
    def set_document(self, document: PdfDocument | None) -> None:
        self.document = document
        self.renderer = Renderer(document, cache_size=2000) if document else None
        self.rebuild()

    def rebuild(self, select: list[int] | None = None) -> None:
        if select is None:
            select = self.selected_indices()
        vadj = self.get_vadjustment()
        scroll = vadj.get_value()
        self.listbox.remove_all()
        self.rows = []
        if not self.document:
            return
        if self.renderer:
            self.renderer.cancel_all()
        for i in range(self.document.page_count):
            row = ThumbRow(self, i)
            self.rows.append(row)
            self.listbox.append(row)
            self.renderer.request(i, THUMB_WIDTH / max(self.document.doc[i].rect.width, 1)
                                  * self.get_scale_factor(), self._on_rendered)
        self.select_pages(select)
        if self._current is not None:
            self.show_page(self._current)
        GLib.idle_add(lambda: vadj.set_value(scroll) and False)

    def _on_rendered(self, index: int, texture: Gdk.Texture) -> None:
        if index < len(self.rows):
            self.rows[index].image.texture = texture
            self.rows[index].image.queue_draw()

    # ---- selection ------------------------------------------------------
    def selected_indices(self) -> list[int]:
        return sorted(i for i in self.selection if 0 <= i < len(self.rows))

    def select_pages(self, indices) -> None:
        self.selection = {i for i in indices if 0 <= i < len(self.rows)}
        if self.selection:
            self._anchor = min(self.selection)
        for row in self.rows:
            if row.index in self.selection:
                row.add_css_class("thumb-selected")
            else:
                row.remove_css_class("thumb-selected")
        debug.log("selection", self.selected_indices())

    def _on_row_pressed(self, row: ThumbRow, gesture: Gtk.GestureClick, n_press: int) -> None:
        if n_press != 1 or row._editing:
            return
        state = gesture.get_current_event_state()
        i = row.index
        self._pending_single = None
        if state & Gdk.ModifierType.CONTROL_MASK:
            self.select_pages(self.selection ^ {i})
            self._anchor = i
        elif state & Gdk.ModifierType.SHIFT_MASK and self._anchor is not None:
            lo, hi = sorted((self._anchor, i))
            anchor = self._anchor
            self.select_pages(range(lo, hi + 1))
            self._anchor = anchor
        elif i in self.selection and len(self.selection) > 1:
            # Keep the multi-selection so it can be dragged; collapse on release.
            self._pending_single = i
        else:
            self.select_pages([i])
            self.emit("page-activated", i)
        row.grab_focus()  # so Delete / Ctrl+C / Ctrl+V reach the window shortcuts

    def _on_row_released(self, row: ThumbRow, _n_press: int) -> None:
        if self._pending_single == row.index:
            self._pending_single = None
            self.select_pages([row.index])
            self.emit("page-activated", row.index)

    def show_page(self, index: int) -> None:
        """Follow the page view: mark the current page and keep it visible.

        The selection is deliberately left alone: it only changes on user clicks
        and page operations, so Delete / Ctrl+C always act on what was clicked.
        """
        self._current = index
        if not (0 <= index < len(self.rows)):
            return
        for row in self.rows:
            if row.index == index:
                row.add_css_class("thumb-current")
            else:
                row.remove_css_class("thumb-current")
        ok, bounds = self.rows[index].compute_bounds(self.listbox)
        if ok:
            vadj = self.get_vadjustment()
            y0, y1 = bounds.get_y(), bounds.get_y() + bounds.get_height()
            if y0 < vadj.get_value() or y1 > vadj.get_value() + vadj.get_page_size():
                vadj.set_value(y0 - 8)

    def _on_row_activated(self, _listbox, row):
        # Keyboard activation (Enter / Space on a focused thumbnail)
        self.select_pages([row.index])
        self.emit("page-activated", row.index)

    # ---- drag source ----------------------------------------------------
    def _on_drag_prepare(self, _source, _x, _y, row: ThumbRow):
        if row._editing:
            return None
        self._pending_single = None
        if row.index not in self.selection:
            self.select_pages([row.index])
        indices = self.selected_indices()
        debug.log("drag prepare", indices)
        data = self.document.extract_pages(indices)
        clipboard.current_drag = clipboard.LocalDrag(self.document.id, indices, data)
        return clipboard.pages_provider(data)

    def _on_drag_begin(self, source, _drag, row: ThumbRow):
        paintable = Gtk.WidgetPaintable.new(row.image)
        source.set_icon(paintable, THUMB_WIDTH // 2, 20)

    def _on_drag_end(self, _source, _drag, _delete):
        GLib.idle_add(lambda: setattr(clipboard, "current_drag", None) or False)

    # ---- drop target ----------------------------------------------------
    def _insertion_index(self, y: float) -> tuple[int, ThumbRow | None, bool]:
        row = self.listbox.get_row_at_y(int(y))
        if row is None:
            last = self.rows[-1] if self.rows else None
            return len(self.rows), last, True
        ok, bounds = row.compute_bounds(self.listbox)
        after = ok and y > bounds.get_y() + bounds.get_height() / 2
        return row.get_index() + (1 if after else 0), row, after

    def _set_drop_indicator(self, row: ThumbRow | None, after: bool) -> None:
        if self._drop_row is not None:
            self._drop_row.remove_css_class("drop-before")
            self._drop_row.remove_css_class("drop-after")
        self._drop_row = row
        if row is not None:
            row.add_css_class("drop-after" if after else "drop-before")

    def _drop_action(self, drop: Gdk.Drop) -> Gdk.DragAction:
        local = clipboard.current_drag
        if local and self.document and local.document_id == self.document.id and drop.get_drag():
            return Gdk.DragAction.MOVE
        return Gdk.DragAction.COPY

    def _on_drag_motion(self, _target, drop, _x, y):
        if not self.document:
            return 0
        _index, row, after = self._insertion_index(y)
        self._set_drop_indicator(row, after)
        return self._drop_action(drop)

    def _on_drop(self, _target, drop: Gdk.Drop, _x, y):
        self._set_drop_indicator(None, False)
        if not self.document:
            drop.finish(0)
            return False
        index, _row, _after = self._insertion_index(y)
        action = self._drop_action(drop)
        debug.log("drop at", index, "action", action, "local", clipboard.current_drag)
        local = clipboard.current_drag if drop.get_drag() else None
        formats = drop.get_formats()

        if local and formats.contain_mime_type(clipboard.PAGES_MIME):
            if action == Gdk.DragAction.MOVE:
                self._move(local.indices, index)
            else:
                self._insert(index, local.data)
            drop.finish(action)
            return True

        if formats.contain_mime_type(clipboard.PAGES_MIME):
            def got_stream(_drop, result):
                try:
                    stream, _mime = drop.read_finish(result)
                except GLib.Error:
                    drop.finish(0)
                    return
                def got_data(data):
                    if data:
                        self._insert(index, data)
                    drop.finish(Gdk.DragAction.COPY if data else 0)
                clipboard.read_stream(stream, got_data)
            drop.read_async([clipboard.PAGES_MIME], GLib.PRIORITY_DEFAULT, None, got_stream)
            return True

        if formats.contain_gtype(Gdk.FileList):
            def got_files(_drop, result):
                try:
                    files = drop.read_value_finish(result).get_files()
                except GLib.Error:
                    drop.finish(0)
                    return
                at = index
                for f in files:
                    path = f.get_path()
                    if path and path.lower().endswith(".pdf"):
                        with open(path, "rb") as fh:
                            at += self._insert(at, fh.read())
                drop.finish(Gdk.DragAction.COPY)
            drop.read_value_async(Gdk.FileList, GLib.PRIORITY_DEFAULT, None, got_files)
            return True

        drop.finish(0)
        return False

    def _move(self, indices: list[int], target: int) -> None:
        lo, hi = min(indices), max(indices)
        contiguous = hi - lo + 1 == len(indices)
        if contiguous and lo <= target <= hi + 1:
            debug.log("move ignored (dropped onto itself)", indices, target)
            return
        command = MovePages(indices, target)
        self.run(command)
        self.select_pages(command.new_positions())

    def _insert(self, at: int, data: bytes) -> int:
        command = InsertPages(at, data)
        self.run(command)
        self.select_pages(list(range(at, at + command.count)))
        return command.count

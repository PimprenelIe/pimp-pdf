# SPDX-License-Identifier: AGPL-3.0-or-later
"""Undo/redo stack (command pattern)."""

from __future__ import annotations

from typing import Callable


class Command:
    """A reversible operation on a :class:`pimppdf.document.PdfDocument`."""

    label = ""

    def do(self, document) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def undo(self, document) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class History:
    def __init__(self, document, on_change: Callable[[], None] | None = None):
        self._document = document
        self._undo: list[Command] = []
        self._redo: list[Command] = []
        # Position (len of undo stack) matching the saved file; None = unreachable.
        self._saved_at: int | None = 0
        self._on_change = on_change

    def _notify(self) -> None:
        if self._on_change:
            self._on_change()

    def push(self, command: Command) -> None:
        command.do(self._document)
        self._undo.append(command)
        self._redo.clear()
        if self._saved_at is not None and self._saved_at > len(self._undo) - 1:
            self._saved_at = None
        self._notify()

    def undo(self) -> bool:
        if not self._undo:
            return False
        command = self._undo.pop()
        command.undo(self._document)
        self._redo.append(command)
        self._notify()
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        command = self._redo.pop()
        command.do(self._document)
        self._undo.append(command)
        self._notify()
        return True

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def mark_saved(self) -> None:
        self._saved_at = len(self._undo)
        self._notify()

    @property
    def is_modified(self) -> bool:
        return self._saved_at != len(self._undo)

# SPDX-License-Identifier: AGPL-3.0-or-later
"""Background work in a separate process (MuPDF/Ghostscript never block the UI)."""

from __future__ import annotations

import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from typing import Callable

from gi.repository import GLib

_executor: ProcessPoolExecutor | None = None


def executor() -> ProcessPoolExecutor:
    global _executor
    if _executor is None:
        _executor = ProcessPoolExecutor(max_workers=2,
                                        mp_context=multiprocessing.get_context("spawn"))
    return _executor


def run(fn: Callable, *args, on_done: Callable, on_error: Callable | None = None):
    """Run ``fn(*args)`` in the worker; callbacks are called on the main loop."""
    future = executor().submit(fn, *args)

    def done(fut):
        def deliver():
            try:
                result = fut.result()
            except Exception as exc:  # noqa: BLE001
                if on_error:
                    on_error(exc)
                return False
            on_done(result)
            return False
        GLib.idle_add(deliver)
    future.add_done_callback(done)
    return future


def shutdown() -> None:
    if _executor is not None:
        _executor.shutdown(wait=False, cancel_futures=True)

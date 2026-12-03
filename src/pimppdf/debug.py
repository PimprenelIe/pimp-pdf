# SPDX-License-Identifier: AGPL-3.0-or-later
"""Opt-in debug traces: run with PIMPPDF_DEBUG=1."""

import os
import sys

ENABLED = bool(os.environ.get("PIMPPDF_DEBUG"))


def log(*args) -> None:
    if ENABLED:
        print("[pimp-pdf]", *args, file=sys.stderr, flush=True)

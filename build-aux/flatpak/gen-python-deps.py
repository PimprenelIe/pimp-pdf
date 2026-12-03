#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generate python3-requirements.json (Flatpak module) from PyPI wheels.

Like flatpak-pip-generator, but only reads PyPI's JSON API (nothing is
downloaded): for each package it picks the wheel matching the runtime's
Python for x86_64 and aarch64 (or a pure-Python wheel) and records its URL
and sha256. Re-run it after changing PACKAGES or the runtime version:

    python3 build-aux/flatpak/gen-python-deps.py > build-aux/flatpak/python3-requirements.json
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request

PYTHON = "cp314"                 # Python of org.gnome.Platform//51
ARCHES = {"x86_64": "x86_64", "aarch64": "aarch64"}

# Application dependencies and their whole dependency tree (Linux, CPython).
# Pinned where the app is tested with that exact version; None = latest.
PACKAGES = {
    # PDF engine
    "pymupdf": "1.26.7",
    # pikepdf (page operations) and its dependencies
    "pikepdf": "10.3.0", "pillow": None, "deprecated": None, "wrapt": None,
    "lxml": None, "packaging": None,
    # numbers (preflight, ink reduction)
    "numpy": "2.3.5",
    # certificates and PAdES signatures
    "cryptography": "51.0.0", "cffi": "2.1.1", "pycparser": None,
    "pyhanko": "0.38.2", "pyhanko-certvalidator": "0.33.0", "asn1crypto": "1.5.1",
    "oscrypto": "1.3.0", "tzlocal": "5.4.5", "uritools": "7.0.1", "certifi": None,
    "aiohttp": "3.14.5", "aiohappyeyeballs": "2.7.1", "aiosignal": "1.4.0",
    "frozenlist": "1.8.0", "multidict": "7.2.1", "propcache": "0.5.4", "yarl": "1.25.1",
    "attrs": None, "idna": None,
}


def release(name: str, version: str | None) -> tuple[str, list[dict]]:
    url = f"https://pypi.org/pypi/{name}/{version}/json" if version else f"https://pypi.org/pypi/{name}/json"
    with urllib.request.urlopen(url, timeout=30) as response:
        data = json.load(response)
    return data["info"]["version"], data["urls"]


def pick(files: list[dict], arch: str | None) -> dict | None:
    """Best wheel for the runtime: exact CPython ABI, then abi3, then pure Python."""
    def ok_platform(fn: str) -> bool:
        return arch is None or (re.search(r"manylinux[^-]*_" + arch + r"\.whl$", fn) is not None)

    wheels = [f for f in files if f["filename"].endswith(".whl")]
    for pattern in ((rf"-{PYTHON}-{PYTHON}-", r"-cp3\d+-abi3-") if arch else ()):
        for f in wheels:
            if re.search(pattern, f["filename"]) and ok_platform(f["filename"]):
                return f
    if arch is None:
        for f in wheels:
            if re.search(r"-py3(?:\.py\d)?-none-any\.whl$|-py2\.py3-none-any\.whl$", f["filename"]):
                return f
    return None


def main() -> None:
    sources, names = [], []
    for name, wanted in PACKAGES.items():
        version, files = release(name, wanted)
        # compiled wheels first (some packages also ship a slower pure-Python one)
        compiled = {a: pick(files, w) for a, w in ARCHES.items()}
        if all(compiled.values()):
            for flatpak_arch, wheel in compiled.items():
                sources.append({"type": "file", "url": wheel["url"],
                                "sha256": wheel["digests"]["sha256"], "only-arches": [flatpak_arch]})
        else:
            pure = pick(files, None)
            if pure is None:
                sys.exit(f"{name} {version}: pas de wheel {PYTHON} pour {', '.join(ARCHES)}")
            sources.append({"type": "file", "url": pure["url"], "sha256": pure["digests"]["sha256"]})
        names.append(f"{name}=={version}")
        print(f"{name} {version}", file=sys.stderr)
    module = {
        "name": "python3-requirements",
        "buildsystem": "simple",
        "build-commands": [
            "pip3 install --verbose --exists-action=i --no-index --find-links=\"file://${PWD}\" "
            "--prefix=${FLATPAK_DEST} --no-build-isolation " + " ".join(f'"{n}"' for n in names)
        ],
        "sources": sources,
    }
    json.dump(module, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()

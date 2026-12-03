# Pimp Pdf

Lecteur et éditeur de PDF pour GNOME (GTK 4 / libadwaita, Python, PyMuPDF).

## Développement

```bash
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-pymupdf python3-pikepdf python3-numpy \
  python3-cryptography ghostscript fonts-liberation python3-pytest meson
PYTHONPATH=src python3 -m pimppdf fichier.pdf
python3 -m pytest -q tests
```

Certification numérique (signature PAdES) : nécessite pyHanko, absent des dépôts Ubuntu :
`pip install --user pyhanko` (ou dans un environnement virtuel avec `--system-site-packages`).

## Paquets

- Debian/Ubuntu : `dpkg-buildpackage -us -uc -b` puis `sudo apt install ../pimp-pdf_*.deb`
- Flatpak (runtime GNOME 51) : `flatpak-builder --user --install --install-deps-from=flathub --force-clean build-flatpak build-aux/flatpak/io.github.PimprenelIe.PimpPdf.yml`
  - Ghostscript est compilé dans le Flatpak ; les modules Python sont des wheels listés dans
    `build-aux/flatpak/python3-requirements.json`, à régénérer après un changement de version :
    `python3 build-aux/flatpak/gen-python-deps.py > build-aux/flatpak/python3-requirements.json`
  - Les profils CMJN du système sont lus en lecture seule (`--filesystem=host-os:ro`) ;
    on peut aussi en déposer dans `~/.local/share/color/icc`.

Licence : AGPL-3.0-or-later — © 2026 Nicolas VINCENT

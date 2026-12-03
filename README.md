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
- Flatpak : générer `build-aux/flatpak/python3-requirements.json` avec `flatpak-pip-generator`, puis
  `flatpak-builder --user --install build-flatpak build-aux/flatpak/io.github.nicolasvincent.PimpPdf.yml`

Licence : AGPL-3.0-or-later — © 2026 Nicolas VINCENT

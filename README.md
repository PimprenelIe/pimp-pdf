# Pimp Pdf

Lecteur et éditeur de PDF pour GNOME (GTK 4 / libadwaita, Python, PyMuPDF).

## Installation

Pimp Pdf est distribué sous forme de fichier Flatpak, qui fonctionne sur la plupart des
distributions Linux (PC x86_64).

1. Si Flatpak n'est pas encore installé (Ubuntu, Debian…) :

   ```bash
   sudo apt install flatpak
   ```

2. Télécharger le fichier `pimp-pdf-<version>-x86_64.flatpak` de la dernière version dans
   [Releases](https://github.com/PimprenelIe/pimp-pdf/releases).

3. L'installer depuis le dossier où il a été téléchargé :

   ```bash
   flatpak install --user ./pimp-pdf-*-x86_64.flatpak
   ```

   Le runtime GNOME nécessaire est téléchargé automatiquement depuis Flathub s'il n'est pas déjà présent.

Pimp Pdf apparaît ensuite dans le menu des applications. On peut aussi le lancer en ligne de commande :

```bash
flatpak run io.github.PimprenelIe.PimpPdf fichier.pdf
```

**Mettre à jour** : télécharger le fichier de la nouvelle version et relancer la même commande
`flatpak install`.

**Désinstaller** :

```bash
flatpak uninstall --user io.github.PimprenelIe.PimpPdf
```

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
- Flatpak (runtime GNOME 51) : `flatpak-builder --user --install --install-deps-from=flathub --force-clean --disable-rofiles-fuse build-flatpak build-aux/flatpak/io.github.PimprenelIe.PimpPdf.yml`
  - Ghostscript est compilé dans le Flatpak ; les modules Python sont des wheels listés dans
    `build-aux/flatpak/python3-requirements.json`, à régénérer après un changement de version :
    `python3 build-aux/flatpak/gen-python-deps.py > build-aux/flatpak/python3-requirements.json`
  - Les profils CMJN du système sont lus en lecture seule (`--filesystem=host-os:ro`) ;
    on peut aussi en déposer dans `~/.local/share/color/icc`.

### Publier une version

1. Compiler en exportant dans un dépôt local (`repo/`, ignoré par git) :

   ```bash
   flatpak-builder --user --force-clean --disable-rofiles-fuse --repo=repo build-flatpak build-aux/flatpak/io.github.PimprenelIe.PimpPdf.yml
   ```

2. Emballer le fichier à distribuer (les fichiers `*.flatpak` sont ignorés par git) :

   ```bash
   flatpak build-bundle repo pimp-pdf-0.1.0-x86_64.flatpak io.github.PimprenelIe.PimpPdf --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo
   ```

3. Sur GitHub : *Releases → Draft a new release*, tag `v0.1.0`, joindre le fichier `.flatpak`, publier.

Licence : AGPL-3.0-or-later — © 2026 Nicolas VINCENT

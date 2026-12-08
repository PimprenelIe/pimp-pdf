# Publication de Pimp Pdf.
#   make release BUMP=minor NOTES="Ce qui change"   tout enchaîner
#   make help                                       liste des cibles

SHELL := /bin/bash
.ONESHELL:
.SHELLFLAGS := -eu -o pipefail -c

PKG          := pimp-pdf
APP_ID       := io.github.PimprenelIe.PimpPdf
PPA          := ppa:pimprenelle54/pimp-pdf
VERSION_FILE := src/pimppdf/VERSION
METAINFO     := data/$(APP_ID).metainfo.xml
MANIFEST     := build-aux/flatpak/$(APP_ID).yml
FLATHUB      := https://dl.flathub.org/repo/flathub.flatpakrepo
OUT          := package

VERSION     := $(shell cat $(VERSION_FILE))
DEB_VERSION := $(shell dpkg-parsechangelog -S Version)
DIST        := $(shell dpkg-parsechangelog -S Distribution)

# dch signe l'entrée avec DEBFULLNAME/DEBEMAIL : par défaut, ceux de l'entrée précédente.
DEBFULLNAME ?= $(shell dpkg-parsechangelog -S Maintainer | sed 's/ *<.*//')
DEBEMAIL    ?= $(shell dpkg-parsechangelog -S Maintainer | sed 's/.*<\(.*\)>.*/\1/')
NOTES ?=
export DEBFULLNAME DEBEMAIL NOTES

.PHONY: help version bump-major bump-minor bump-patch ppa-retry source deb flatpak upload push release

help:
	@echo "Version actuelle : $(VERSION) (Debian : $(DEB_VERSION), $(DIST))"
	echo
	echo "  make release BUMP=major|minor|patch NOTES=\"...\"  bump, source, deb, flatpak, envoi PPA, push"
	echo "  make bump-minor NOTES=\"...\"   VERSION + metainfo + debian/changelog, commit et tag"
	echo "  make source                    paquet source signé pour Launchpad (debuild -S)"
	echo "  make deb                       .deb local"
	echo "  make flatpak                   $(PKG)-$(VERSION)-x86_64.flatpak"
	echo "  (tous les paquets vont dans $(OUT)/, ignoré par git)"
	echo "  make upload                    envoi sur $(PPA) (demande confirmation)"
	echo "  make push                      git push du commit et du tag (demande confirmation)"
	echo "  make ppa-retry [NOTES=...]     ~ppaN+1 si Launchpad a refusé ou raté la compilation"

version:
	@echo $(VERSION)

bump-major bump-minor bump-patch: bump-%:
	@test -n "$$NOTES" || { echo 'NOTES="..." est obligatoire (texte du changelog).'; exit 1; }
	git diff --quiet && git diff --cached --quiet || { echo "Des modifications ne sont pas commitées."; exit 1; }
	IFS=. read -r MA MI PA <<< "$(VERSION)"
	case "$*" in
	  major) MA=$$((MA + 1)); MI=0; PA=0 ;;
	  minor) MI=$$((MI + 1)); PA=0 ;;
	  patch) PA=$$((PA + 1)) ;;
	esac
	NEW="$$MA.$$MI.$$PA"
	if git rev-parse -q --verify "refs/tags/v$$NEW" > /dev/null; then echo "Le tag v$$NEW existe déjà."; exit 1; fi
	echo "$(VERSION) -> $$NEW"
	echo "$$NEW" > $(VERSION_FILE)
	python3 - "$(METAINFO)" "$$NEW" <<'EOF'
	import datetime, html, os, sys
	path, version = sys.argv[1:]
	entry = (f'<releases>\n    <release version="{version}" date="{datetime.date.today()}">\n'
	         f'      <description><p>{html.escape(os.environ["NOTES"])}</p></description>\n    </release>')
	text = open(path, encoding="utf-8").read()
	open(path, "w", encoding="utf-8").write(text.replace("<releases>", entry, 1))
	EOF
	dch -v "$$NEW~ppa1" -D "$(DIST)" "$$NOTES"
	git commit -q -am "chore: version $$NEW"
	git tag -a "v$$NEW" -m "Version $$NEW"
	echo "Commit et tag v$$NEW créés (rien n'est poussé)."

ppa-retry:
	@N=$$(sed -n 's/.*~ppa\([0-9]\+\)$$/\1/p' <<< "$(DEB_VERSION)")
	NEW="$(VERSION)~ppa$$((N + 1))"
	dch -v "$$NEW" -D "$(DIST)" "$${NOTES:-Nouvelle construction pour le PPA.}"
	git commit -q -am "chore: paquet $$NEW"
	echo "debian/changelog passé en $$NEW. Lancer : make source upload"

# dpkg-buildpackage écrit toujours dans le dossier parent : on rapatrie dans $(OUT)/.
source:
	debuild -S
	mkdir -p $(OUT)
	mv ../$(PKG)_$(DEB_VERSION).dsc ../$(PKG)_$(DEB_VERSION).tar.* ../$(PKG)_$(DEB_VERSION)_source.* $(OUT)/

deb:
	dpkg-buildpackage -us -uc -b
	mkdir -p $(OUT)
	mv ../$(PKG)_$(DEB_VERSION)_all.deb ../$(PKG)_$(DEB_VERSION)_*.buildinfo ../$(PKG)_$(DEB_VERSION)_*.changes $(OUT)/
	cp $(OUT)/$(PKG)_$(DEB_VERSION)_all.deb $(OUT)/$(PKG)_$(VERSION)_all.deb
	echo "-> $(OUT)/$(PKG)_$(VERSION)_all.deb"

flatpak:
	flatpak-builder --user --force-clean --disable-rofiles-fuse --repo=repo build-flatpak $(MANIFEST)
	mkdir -p $(OUT)
	flatpak build-bundle repo $(OUT)/$(PKG)-$(VERSION)-x86_64.flatpak $(APP_ID) --runtime-repo=$(FLATHUB)

upload:
	@CHANGES=$(OUT)/$(PKG)_$(DEB_VERSION)_source.changes
	test -f "$$CHANGES" || { echo "$$CHANGES introuvable : lancer make source."; exit 1; }
	read -rp "Envoyer $$CHANGES vers $(PPA) ? [o/N] " r
	[[ $$r == [oO] ]] || { echo "Envoi annulé."; exit 1; }
	dput $(PPA) "$$CHANGES"

push:
	@read -rp "Pousser la branche et le tag v$(VERSION) ? [o/N] " r
	[[ $$r == [oO] ]] || { echo "Push annulé."; exit 1; }
	git push --follow-tags

# Chaque étape relance make pour relire la nouvelle version après le bump.
release:
	@case "$(BUMP)" in major|minor|patch) ;; *) echo 'BUMP=major|minor|patch est obligatoire.'; exit 1 ;; esac
	$(MAKE) --no-print-directory bump-$(BUMP)
	$(MAKE) --no-print-directory source deb flatpak
	$(MAKE) --no-print-directory upload
	$(MAKE) --no-print-directory push
	echo "Reste à faire : release GitHub v$$(cat $(VERSION_FILE)) avec le .flatpak et le .deb de $(OUT)/"

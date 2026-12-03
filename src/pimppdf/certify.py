# SPDX-License-Identifier: AGPL-3.0-or-later
"""Digital certification (PAdES signature) with pyHanko.

pyHanko is optional: without it the dialog explains how to install it.
A personal (self-signed) certificate can be created here; it gives a
technically valid signature that readers show as “not trusted”. A signature
recognised by everyone (eIDAS advanced / qualified) needs a certificate issued
by a trust service provider.
"""

from __future__ import annotations

import datetime
import importlib.util
import os
import re

from gi.repository import Adw, Gio, GLib, Gtk

from . import workers


def pyhanko_available() -> bool:
    return importlib.util.find_spec("pyhanko") is not None


def certificates_dir() -> str:
    path = os.path.join(GLib.get_user_data_dir(), "pimp-pdf", "certificats")
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def create_self_signed(name: str, email: str, password: str, years: int = 3) -> bytes:
    """PKCS#12 (key + self-signed certificate) protected by ``password``."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    if not name.strip():
        raise ValueError("Indiquez votre nom.")
    if len(password) < 6:
        raise ValueError("Choisissez un mot de passe d'au moins 6 caractères.")
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    attrs = [x509.NameAttribute(NameOID.COMMON_NAME, name.strip())]
    if email.strip():
        attrs.append(x509.NameAttribute(NameOID.EMAIL_ADDRESS, email.strip()))
    subject = x509.Name(attrs)
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (x509.CertificateBuilder()
               .subject_name(subject).issuer_name(subject)
               .public_key(key.public_key())
               .serial_number(x509.random_serial_number())
               .not_valid_before(now - datetime.timedelta(minutes=5))
               .not_valid_after(now + datetime.timedelta(days=365 * years))
               .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
               .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True,
                                            key_encipherment=False, data_encipherment=False,
                                            key_agreement=False, key_cert_sign=False, crl_sign=False,
                                            encipher_only=False, decipher_only=False), critical=True)
               .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION,
                                                     x509.ObjectIdentifier("1.3.6.1.4.1.311.10.3.12")]),
                              critical=False))
    if email.strip():
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.RFC822Name(email.strip())]),
                                        critical=False)
    cert = builder.sign(key, hashes.SHA256())
    return pkcs12.serialize_key_and_certificates(
        name.strip().encode(), key, cert, None,
        serialization.BestAvailableEncryption(password.encode()))


def sign_pdf(data: bytes, p12: bytes, password: str, reason: str = "", location: str = "",
             tsa_url: str = "") -> bytes:
    """PAdES signature (worker-process entry point)."""
    from io import BytesIO

    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import fields, signers, timestamps

    signer = signers.SimpleSigner.load_pkcs12_data(p12, other_certs=None,
                                                   passphrase=password.encode() if password else None)
    if signer is None:
        raise ValueError("Certificat ou mot de passe incorrect.")
    writer = IncrementalPdfFileWriter(BytesIO(data), strict=False)
    meta = signers.PdfSignatureMetadata(
        field_name="Signature-PimpPdf", reason=reason or None, location=location or None,
        md_algorithm="sha256", subfilter=fields.SigSeedSubFilter.PADES)
    timestamper = timestamps.HTTPTimeStamper(tsa_url) if tsa_url else None
    out = signers.sign_pdf(writer, meta, signer=signer, timestamper=timestamper)
    return out.getvalue()


class CertifyDialog(Adw.Dialog):
    __gtype_name__ = "PimpPdfCertifyDialog"

    def __init__(self, window):
        super().__init__(title="Certifier le document", content_width=520)
        self.window = window
        self.p12_path: str | None = None
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel = Gtk.Button(label="Annuler")
        cancel.connect("clicked", lambda *_: self.close())
        header.pack_start(cancel)
        self.spinner = Adw.Spinner(visible=False)
        header.pack_end(self.spinner)
        self.sign_button = Gtk.Button(label="Signer et enregistrer…", css_classes=["suggested-action"])
        self.sign_button.connect("clicked", self._sign)
        header.pack_end(self.sign_button)
        toolbar.add_top_bar(header)
        self.banner = Adw.Banner(revealed=False)
        toolbar.add_top_bar(self.banner)

        page = Adw.PreferencesPage()
        intro = Adw.PreferencesGroup(
            description="Ajoute une signature numérique (PAdES) qui prouve qui a signé et que le "
                        "document n'a pas été modifié depuis. Toute modification ultérieure "
                        "invalidera la signature : signez en dernier.")
        page.add(intro)

        cert = Adw.PreferencesGroup(title="Certificat")
        self.cert_row = Adw.ActionRow(title="Aucun certificat", subtitle="Fichier .p12 / .pfx")
        choose = Gtk.Button(label="Choisir…", valign=Gtk.Align.CENTER)
        choose.connect("clicked", self._choose)
        self.cert_row.add_suffix(choose)
        cert.add(self.cert_row)
        self.password = Adw.PasswordEntryRow(title="Mot de passe du certificat")
        cert.add(self.password)
        create = Adw.ExpanderRow(title="Créer un certificat personnel",
                                 subtitle="Auto-signé : valide techniquement, mais affiché "
                                          "« non approuvé » par les lecteurs PDF")
        self.new_name = Adw.EntryRow(title="Nom")
        self.new_email = Adw.EntryRow(title="Adresse e-mail (facultatif)")
        self.new_password = Adw.PasswordEntryRow(title="Mot de passe (6 caractères min.)")
        self.new_password2 = Adw.PasswordEntryRow(title="Confirmer le mot de passe")
        for row in (self.new_name, self.new_email, self.new_password, self.new_password2):
            create.add_row(row)
        make = Gtk.Button(label="Créer le certificat", halign=Gtk.Align.END,
                          margin_top=6, margin_bottom=6, margin_end=6)
        make.connect("clicked", self._create)
        create.add_row(make)
        cert.add(create)
        page.add(cert)

        details = Adw.PreferencesGroup(title="Détails (facultatif)")
        self.reason = Adw.EntryRow(title="Motif (ex. « Lu et approuvé »)")
        self.location = Adw.EntryRow(title="Lieu")
        self.tsa = Adw.EntryRow(title="Serveur d'horodatage (URL TSA)")
        for row in (self.reason, self.location, self.tsa):
            details.add(row)
        page.add(details)

        trust = Adw.PreferencesGroup(
            description="Une signature reconnue partout (eIDAS avancée ou qualifiée) nécessite un "
                        "certificat délivré par un prestataire de confiance. Les cartes et clés "
                        "matérielles (PKCS#11) ne sont pas encore prises en charge.")
        page.add(trust)
        toolbar.set_content(page)
        self.set_child(toolbar)

        if not pyhanko_available():
            self._error("Le module pyHanko n'est pas installé : "
                        "« pip install --user pyhanko » puis relancez Pimp Pdf.")
            self.sign_button.set_sensitive(False)

    def _error(self, text: str) -> None:
        self.banner.set_title(text)
        self.banner.set_revealed(True)

    def _set_p12(self, path: str) -> None:
        self.p12_path = path
        self.cert_row.set_title(os.path.basename(path))
        self.cert_row.set_subtitle(os.path.dirname(path))

    def _choose(self, _b) -> None:
        dialog = Gtk.FileDialog(title="Certificat de signature", initial_folder=Gio.File.new_for_path(certificates_dir()))
        flt = Gtk.FileFilter(name="Certificats PKCS#12")
        for suffix in ("p12", "pfx", "P12", "PFX"):
            flt.add_suffix(suffix)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dialog.set_filters(filters)

        def done(d, result):
            try:
                self._set_p12(d.open_finish(result).get_path())
            except GLib.Error:
                pass
        dialog.open(self.window, None, done)

    def _create(self, _b) -> None:
        if self.new_password.get_text() != self.new_password2.get_text():
            self._error("Les deux mots de passe sont différents.")
            return
        try:
            data = create_self_signed(self.new_name.get_text(), self.new_email.get_text(),
                                      self.new_password.get_text())
        except Exception as exc:  # noqa: BLE001
            self._error(str(exc))
            return
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", self.new_name.get_text().strip()).strip("-") or "certificat"
        path = os.path.join(certificates_dir(), f"{slug}.p12")
        n = 2
        while os.path.exists(path):
            path = os.path.join(certificates_dir(), f"{slug}-{n}.p12")
            n += 1
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        self._set_p12(path)
        self.password.set_text(self.new_password.get_text())
        if pyhanko_available():
            self.banner.set_revealed(False)
        self.window.toast("Certificat créé")

    def _sign(self, _b) -> None:
        if not self.p12_path:
            self._error("Choisissez ou créez un certificat.")
            return
        base = os.path.splitext(self.window.document.file_name)[0]
        folder = os.path.dirname(self.window.document.path) if self.window.document.path else None
        dialog = Gtk.FileDialog(title="Enregistrer le PDF signé", initial_name=f"{base}-signé.pdf")
        if folder:
            dialog.set_initial_folder(Gio.File.new_for_path(folder))
        dialog.save(self.window, None, self._save_to)

    def _save_to(self, dialog, result) -> None:
        try:
            target = dialog.save_finish(result).get_path()
        except GLib.Error:
            return
        try:
            with open(self.p12_path, "rb") as f:
                p12 = f.read()
        except OSError as exc:
            self._error(f"Certificat illisible : {exc}")
            return
        self.sign_button.set_sensitive(False)
        self.spinner.set_visible(True)
        self.banner.set_revealed(False)

        def done(signed: bytes):
            self.spinner.set_visible(False)
            self.sign_button.set_sensitive(True)
            tmp = target + ".part"
            with open(tmp, "wb") as f:
                f.write(signed)
            os.replace(tmp, target)
            self.close()
            self.window.toast(f"Document signé : {os.path.basename(target)}")

        def fail(exc: Exception):
            self.spinner.set_visible(False)
            self.sign_button.set_sensitive(True)
            text = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
            if "mac" in text.lower() or "password" in text.lower() or "decrypt" in text.lower():
                text = "Mot de passe du certificat incorrect."
            self._error(f"Signature impossible : {text}")

        workers.run(sign_pdf, self.window.document.to_bytes(), p12, self.password.get_text(),
                    self.reason.get_text(), self.location.get_text(), self.tsa.get_text().strip(),
                    on_done=done, on_error=fail)

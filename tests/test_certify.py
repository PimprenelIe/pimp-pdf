import pytest

from pimppdf.certify import create_self_signed, pyhanko_available, sign_pdf
from conftest import make_pdf


def test_self_signed_certificate_roundtrip():
    from cryptography.hazmat.primitives.serialization import pkcs12
    data = create_self_signed("Jeanne Test", "jeanne@example.org", "secret123")
    key, cert, _ = pkcs12.load_key_and_certificates(data, b"secret123")
    assert key is not None and "Jeanne Test" in cert.subject.rfc4514_string()
    with pytest.raises(ValueError):
        pkcs12.load_key_and_certificates(data, b"wrong")
    with pytest.raises(ValueError):
        create_self_signed("", "", "secret123")


@pytest.mark.skipif(not pyhanko_available(), reason="pyHanko non installé")
def test_pades_signature_is_valid():
    from io import BytesIO

    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    p12 = create_self_signed("Jeanne Test", "", "secret123")
    signed = sign_pdf(make_pdf(2), p12, "secret123", "Lu et approuvé", "Strasbourg")
    reader = PdfFileReader(BytesIO(signed))
    status = validate_pdf_signature(reader.embedded_signatures[0])
    assert status.intact and status.valid  # untrusted (self-signed) but intact

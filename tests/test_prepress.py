import pikepdf
import pymupdf
import pytest

from conftest import make_pdf
from pimppdf import prepress

pytestmark = pytest.mark.skipif(not prepress.ghostscript(), reason="ghostscript missing")


def colour_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.draw_rect(pymupdf.Rect(50, 50, 300, 200), color=None, fill=(0.9, 0.1, 0.1))
    page.insert_text((60, 260), "Texte noir", fontsize=20, color=(0, 0, 0))
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 40), False)
    pix.clear_with(200)
    page.insert_image(pymupdf.Rect(50, 300, 150, 400), pixmap=pix)
    return doc.tobytes()


def first_page(data):
    doc = pymupdf.open(stream=data, filetype="pdf")
    return doc, doc[0]


def test_grayscale_keeps_text_and_reduces_ink():
    gray = prepress.grayscale(colour_pdf(), ink=1.0)
    doc, page = first_page(gray)
    assert "Texte noir" in page.get_text()  # still live text (vector)
    pix = page.get_pixmap(dpi=36)
    assert pix.colorspace.n in (1, 3)
    full = page.get_pixmap(dpi=36, colorspace=pymupdf.csGRAY)
    light = first_page(prepress.grayscale(colour_pdf(), ink=0.5))[1].get_pixmap(dpi=36, colorspace=pymupdf.csGRAY)
    assert min(light.samples) > min(full.samples) + 60  # blacks are lighter
    # red area → gray, no colour left
    report = prepress.analyse(gray)
    assert "RGB" not in report.color_spaces


def test_outline_text_removes_live_text():
    out = prepress.outline_text(colour_pdf())
    assert prepress.analyse(out).text_pages == []
    assert prepress.analyse(colour_pdf()).text_pages == [1]


def test_cmyk_and_pure_black_text():
    profiles = prepress.cmyk_profiles()
    cmyk = prepress.to_cmyk(colour_pdf(), profiles[0][1] if profiles else None)
    report = prepress.analyse(cmyk)
    assert "RGB" not in report.color_spaces and "CMYK" in report.color_spaces
    fixed = prepress.fix_blacks(cmyk, text_pure_k=True)
    pdf = pikepdf.open(prepress._bio(fixed))
    ops = [(list(o), str(op)) for o, op in pikepdf.parse_content_stream(pdf.pages[0])]
    in_text, text_colours = False, []
    for operands, op in ops:
        in_text = True if op == "BT" else False if op == "ET" else in_text
        if in_text and op == "k":
            text_colours.append([float(v) for v in operands])
    assert text_colours and all(c == [0, 0, 0, 1] for c in text_colours)


def test_fonts_and_tac():
    report = prepress.analyse(colour_pdf(), tac_limit=280)
    assert report.fonts and report.fonts[0].name == "Helvetica"
    assert report.tac_max > 0


def test_bleed_and_marks_boxes():
    data = make_pdf(2)
    bled = prepress.set_bleed(data, 3)
    pdf = pikepdf.open(prepress._bio(bled))
    page = pdf.pages[0].obj
    assert [float(v) for v in page.TrimBox] == [0, 0, 595, 842]
    assert [round(float(v), 2) for v in page.MediaBox] == [-8.5, -8.5, 603.5, 850.5]
    marked = prepress.add_marks(bled, prepress.MarkOptions(color_bar=True), name="test.pdf")
    doc = pymupdf.open(stream=marked, filetype="pdf")
    page = doc[0]
    assert page.rect.width > 595 + 2 * 15 * prepress.MM
    assert "10 cm" in page.get_text() and "Contenu 1" in page.get_text()
    guides = prepress.page_guides(page)
    assert round(guides["trim"].width) == 595

import pymupdf
import pytest

from pimppdf.md_edit import apply_markdown_edit, md_tokens
from pimppdf.transcribe import markdown_from_bytes

TEXT = ("Le premier paragraphe de la colonne est assez long pour être réparti sur "
        "plusieurs lignes par la mise en page du document de test.")


def page_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 70), "Titre du document", fontsize=20, fontname="hebo")
    page.insert_textbox(pymupdf.Rect(60, 100, 300, 200), TEXT, fontsize=11, fontname="tiro",
                        color=(0.1, 0.2, 0.6))
    page.insert_text((60, 260), "Une autre ligne qui ne change pas.", fontsize=11)
    return doc.tobytes()


def test_md_tokens_strip_markup():
    md = "# Titre\n\n**Nom** : *Jean* `x`\n\n- point un\n1. deux\n\n| a | b |\n\n---\n"
    assert md_tokens(md) == ["Titre", "Nom", ":", "Jean", "x", "point", "un", "deux"]


def test_word_replacement_is_reflowed_in_place():
    data = page_pdf()
    md = markdown_from_bytes(data, [0])
    edited = md.replace("premier", "tout premier et vraiment").replace("Titre", "Grand titre")
    out, report = apply_markdown_edit(data, 0, md, edited)
    page = pymupdf.open(stream=out, filetype="pdf")[0]
    text = " ".join(page.get_text().split())
    assert "Le tout premier et vraiment paragraphe" in text
    assert "Grand titre du document" in text
    assert "Une autre ligne qui ne change pas." in text  # untouched
    assert text.count("paragraphe") == 1  # old line erased
    assert report["changed"] >= 2 and report["warnings"]
    # colour and serif style kept on the edited paragraph
    span = [s for b in page.get_text("dict")["blocks"] for l in b["lines"] for s in l["spans"]
            if "vraiment" in s["text"]][0]
    assert "Serif" in span["font"] or "Times" in span["font"]
    c = span["color"]
    assert abs((c >> 16) - 0x1a) <= 2 and abs((c >> 8 & 255) - 0x33) <= 2 and abs((c & 255) - 0x99) <= 2
    assert span["size"] == pytest.approx(11)  # re-flowed over the paragraph, no shrinking


def test_no_change_returns_same_bytes_and_unknown_passages_are_reported():
    data = page_pdf()
    md = markdown_from_bytes(data, [0])
    assert apply_markdown_edit(data, 0, md, md)[0] == data
    _out, report = apply_markdown_edit(data, 0, md + "\n\nMot ajouté hors page", md + "\n\nAutre")
    assert report["changed"] == 0 and report["warnings"]

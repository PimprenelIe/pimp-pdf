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


def _line_texts(page) -> list[tuple[str, float]]:
    found = [(" ".join(s["text"] for s in l["spans"]).strip(), round(l["bbox"][1], 1))
             for b in page.get_text("dict")["blocks"] for l in b.get("lines", [])]
    return sorted(found, key=lambda t: t[1])


def test_untouched_lines_keep_their_line_breaks():
    data = page_pdf()
    before = _line_texts(pymupdf.open(stream=data, filetype="pdf")[0])
    md = markdown_from_bytes(data, [0])
    out, _ = apply_markdown_edit(data, 0, md, md.replace("premier", "1er"))
    after = _line_texts(pymupdf.open(stream=out, filetype="pdf")[0])
    assert len(after) == len(before)
    # only the first line of the paragraph changed; the others are identical
    changed = [n for n, (a, b) in enumerate(zip(before, after)) if a != b]
    assert len(changed) == 1 and "1er" in after[changed[0]][0]


def test_short_lines_stay_short():
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    for n, text in enumerate(["12 rue des Lilas", "67000 Strasbourg", "France"]):
        page.insert_text((60, 100 + 14 * n), text, fontsize=11)
    data = doc.tobytes()
    md = markdown_from_bytes(data, [0])
    out, _ = apply_markdown_edit(data, 0, md, md.replace("Lilas", "Roses"))
    texts = [t for t, _y in _line_texts(pymupdf.open(stream=out, filetype="pdf")[0])]
    assert texts == ["12 rue des Roses", "67000 Strasbourg", "France"]


def test_highlight_follows_a_shorter_word():
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 100), "La magie de Transmutation", fontsize=11)
    box = pymupdf.Rect(page.search_for("La magie de Transmutation")[0])
    page.draw_rect(box, color=None, fill=(0.5, 0.8, 0.98), overlay=False)
    data = doc.tobytes()
    md = markdown_from_bytes(data, [0])
    out, _ = apply_markdown_edit(data, 0, md, md.replace("Transmutation", "Test"))
    p = pymupdf.open(stream=out, filetype="pdf")[0]
    fills = [d["rect"] for d in p.get_drawings() if d["type"] == "f"]
    text_end = p.search_for("Test")[0].x1
    assert len(fills) == 1
    assert text_end - 1 <= fills[0].x1 <= text_end + 3  # shrunk with the text


def test_rewritten_line_keeps_its_place_in_the_transcription():
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    writer = pymupdf.TextWriter(page.rect)
    font = pymupdf.Font("helv")
    writer.append((60, 100), "Titre", font=font, fontsize=11)
    writer.append((100, 100), ": suite de la ligne", font=font, fontsize=11)
    writer.append((60, 114), "Deuxième ligne", font=font, fontsize=11)
    writer.append((60, 128), "Troisième ligne", font=font, fontsize=11)
    writer.write_text(page)
    data = doc.tobytes()
    md = markdown_from_bytes(data, [0])
    out, _ = apply_markdown_edit(data, 0, md, md.replace("Titre", "Tit"))
    assert markdown_from_bytes(out, [0]).replace("Tit", "Titre", 1) == md


def _simple_font_pdf() -> bytes:
    """Page written the LibreOffice way: simple TrueType font, one Td/Tf/TJ per text object."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    font = pymupdf.Font("tiro")
    codes = range(32, 127)
    widths = " ".join(str(round(font.glyph_advance(font.has_glyph(c) and c) * 1000)) for c in codes)
    cmap = "\n".join(f"<{c:02x}> <{c:04x}>" for c in codes)
    cm = doc.get_new_xref()
    doc.update_object(cm, "<<>>")
    doc.update_stream(cm, ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
                           f"1 begincodespacerange <20> <7e> endcodespacerange\n"
                           f"{len(codes)} beginbfchar\n{cmap}\nendbfchar\nendcmap end end").encode())
    fx = doc.get_new_xref()
    doc.update_object(fx, f"<< /Type /Font /Subtype /TrueType /BaseFont /Times-Roman "
                          f"/FirstChar 32 /LastChar 126 /Widths [{widths}] /ToUnicode {cm} 0 R >>")
    doc.xref_set_key(page.xref, "Resources", f"<< /Font << /F1 {fx} 0 R >> >>")

    def hexa(text):
        return "<" + text.encode("latin1").hex() + ">"

    stream = (f"0.5 0.8 0.98 rg\n58 697 130 14 re f\nBT\n60 700 Td /F1 12 Tf[{hexa('Titre Long')}]TJ\nET\n"
              f"BT\n115 700 Td /F1 12 Tf[{hexa(': suite')}]TJ\nET\n"
              f"BT\n60 686 Td /F1 12 Tf[{hexa('Deuxieme ligne')}]TJ\nET\n").encode()
    cx = doc.get_new_xref()
    doc.update_object(cx, "<<>>")
    doc.update_stream(cx, stream)
    doc.xref_set_key(page.xref, "Contents", f"{cx} 0 R")
    return doc.tobytes()


def test_word_is_replaced_in_the_content_stream():
    data = _simple_font_pdf()
    md = markdown_from_bytes(data, [0])
    assert "Titre Long" in md
    out, report = apply_markdown_edit(data, 0, md, md.replace("Long", "L"))
    assert not report["warnings"]  # no font substitution: edited in place
    page = pymupdf.open(stream=out, filetype="pdf")[0]
    spans = [s for b in page.get_text("dict")["blocks"] for l in b["lines"] for s in l["spans"]]
    assert len({s["font"] for s in spans}) == 1  # same font everywhere
    # the rest of the row follows the word: it is selectable as one phrase
    assert page.search_for("Titre L : suite")
    assert markdown_from_bytes(out, [0]).replace("Titre L", "Titre Long") == md


@pytest.mark.parametrize("old, new", [("Titre Long", "Titre"), ("Titre Long", "Mon Titre Long"),
                                      ("Titre Long", "Titre Tres Long")])
def test_deletion_and_insertion_are_edited_in_place_too(old, new):
    data = _simple_font_pdf()
    md = markdown_from_bytes(data, [0])
    out, report = apply_markdown_edit(data, 0, md, md.replace(old, new))
    assert not report["warnings"]
    assert markdown_from_bytes(out, [0]) == md.replace(old, new)

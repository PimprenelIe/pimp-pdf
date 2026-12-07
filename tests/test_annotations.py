import pymupdf

from conftest import make_pdf
from pimppdf.annotations import (AddAnnot, DeleteAnnot, EditAnnot, SetFieldValue,
                                 annot_spec, app_annot_at, find_widget, text_box, widget_value)
from pimppdf.commands import MovePages
from pimppdf.document import PdfDocument


def text_spec(text="Bonjour éàç (test)"):
    return {"kind": "text", "rect": text_box((100, 100), text, 12), "text": text,
            "fontsize": 12, "color": [0.8, 0, 0]}


def test_freetext_add_edit_delete_undo(tmp_path):
    d = PdfDocument.from_bytes(make_pdf(2))
    key = d.page_key(0)
    add = AddAnnot(0, text_spec())
    d.history.push(add)
    assert d.page_key(0) != key  # render caches invalidated
    page = d.doc[0]
    hit = app_annot_at(page, pymupdf.Point(105, 105))
    assert hit and hit[0] == add.nm and hit[1]["text"] == "Bonjour éàç (test)"
    new = dict(hit[1], text="Corrigé")
    d.history.push(EditAnnot(0, add.nm, hit[1], new))
    assert app_annot_at(d.doc[0], pymupdf.Point(105, 105))[1]["text"] == "Corrigé"
    d.history.push(DeleteAnnot(0, add.nm, new))
    assert len(list(d.doc[0].annots())) == 0
    d.history.undo()
    d.history.undo()
    assert app_annot_at(d.doc[0], pymupdf.Point(105, 105))[1]["text"] == "Bonjour éàç (test)"
    d.history.undo()
    assert len(list(d.doc[0].annots())) == 0
    d.history.redo()
    d.save(str(tmp_path / "a.pdf"))
    reloaded = pymupdf.open(str(tmp_path / "a.pdf"))
    page = reloaded[0]
    annot = next(page.annots())
    assert annot.type[1] == "FreeText" and "Bonjour" in annot.info["content"]
    assert annot_spec(page, annot)["fontsize"] == 12


def test_highlight_survives_page_move():
    d = PdfDocument.from_bytes(make_pdf(3))
    words = d.doc[1].get_text("words")
    rects = [list(w[:4]) for w in words]
    d.history.push(AddAnnot(1, {"kind": "highlight", "rects": rects, "color": [1, 1, 0]}))
    d.history.push(MovePages([1], 0))
    page = d.doc[0]
    assert next(page.annots()).type[1] == "Highlight"
    d.history.undo()
    d.history.undo()
    assert not list(d.doc[1].annots())


def make_form() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    w = pymupdf.Widget()
    w.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    w.field_name = "nom"
    w.rect = pymupdf.Rect(50, 50, 250, 70)
    w.field_value = ""
    page.add_widget(w)
    c = pymupdf.Widget()
    c.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
    c.field_name = "ok"
    c.rect = pymupdf.Rect(50, 100, 65, 115)
    page.add_widget(c)
    return doc.tobytes()


def test_form_fill_undo(tmp_path):
    d = PdfDocument.from_bytes(make_form())
    assert d.doc.is_form_pdf
    page = d.doc[0]
    text = next(w for w in page.widgets() if w.field_name == "nom")
    box = next(w for w in page.widgets() if w.field_name == "ok")
    d.history.push(SetFieldValue(0, text.xref, "Nicolas"))
    d.history.push(SetFieldValue(0, box.xref, True))
    assert widget_value(find_widget(d.doc[0], text.xref)) == "Nicolas"
    assert widget_value(find_widget(d.doc[0], box.xref)) is True
    d.history.undo()
    assert widget_value(find_widget(d.doc[0], box.xref)) is False
    d.history.redo()
    d.save(str(tmp_path / "f.pdf"))
    values = {w.field_name: w.field_value for w in pymupdf.open(str(tmp_path / "f.pdf"))[0].widgets()}
    assert values["nom"] == "Nicolas" and values["ok"] not in ("Off", False)


def test_signature_annotation_is_editable_and_undoable():
    import base64
    sheet = pymupdf.open()
    sheet.new_page(width=200, height=60).insert_text((10, 40), "Moi", fontsize=30)
    spec = {"kind": "signature", "rect": [100, 100, 300, 160],
            "data": base64.b64encode(sheet.tobytes()).decode("ascii")}
    d = PdfDocument.from_bytes(make_pdf(1))
    add = AddAnnot(0, spec)
    d.history.push(add)
    hit = app_annot_at(d.doc[0], pymupdf.Point(150, 130), kinds=("signature",))
    assert hit and hit[0] == add.nm and hit[1]["kind"] == "signature"
    assert d.doc[0].get_pixmap(clip=pymupdf.Rect(100, 100, 300, 160)).samples != \
        make_blank(d).samples  # the stamp is really drawn
    moved = dict(spec, rect=[120, 120, 320, 180])
    d.history.push(EditAnnot(0, add.nm, spec, moved, "Déplacer"))
    assert app_annot_at(d.doc[0], pymupdf.Point(150, 130), kinds=("signature",)) is not None
    d.history.undo()
    d.history.undo()
    assert len(list(d.doc[0].annots())) == 0


def make_blank(document):
    other = PdfDocument.from_bytes(make_pdf(1))
    return other.doc[0].get_pixmap(clip=pymupdf.Rect(100, 100, 300, 160))

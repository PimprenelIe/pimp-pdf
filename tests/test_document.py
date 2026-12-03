from conftest import make_pdf, page_texts

from pimppdf import compress
from pimppdf.commands import (DeletePages, InsertPages, MovePages, RenamePage,
                              ReplaceDocument, move_order)
from pimppdf.document import PdfDocument


def test_move_order():
    assert move_order(4, [0], 3) == [1, 2, 0, 3]
    assert move_order(4, [3], 0) == [3, 0, 1, 2]
    assert move_order(5, [1, 3], 5) == [0, 2, 4, 1, 3]
    assert move_order(4, [2], 2) == [0, 1, 2, 3]


def test_move_undo_redo(pdf_bytes):
    d = PdfDocument.from_bytes(pdf_bytes)
    d.history.push(MovePages([0], 3))
    assert page_texts(d) == ["Contenu 2", "Contenu 3", "Contenu 1", "Contenu 4"]
    assert d.is_modified
    d.history.undo()
    assert page_texts(d) == ["Contenu 1", "Contenu 2", "Contenu 3", "Contenu 4"]
    assert not d.is_modified
    d.history.redo()
    assert page_texts(d)[2] == "Contenu 1"


def test_delete_and_insert_chain(pdf_bytes):
    d = PdfDocument.from_bytes(pdf_bytes)
    d.history.push(RenamePage(1, "Intro"))
    d.history.push(DeletePages([1, 3]))
    assert page_texts(d) == ["Contenu 1", "Contenu 3"]
    dup = d.extract_pages([0])
    d.history.push(InsertPages(1, dup))
    assert page_texts(d) == ["Contenu 1", "Contenu 1", "Contenu 3"]
    d.history.undo()
    d.history.undo()
    assert page_texts(d) == ["Contenu 1", "Contenu 2", "Contenu 3", "Contenu 4"]
    assert d.page_name(1) == "Intro"
    d.history.undo()
    assert d.page_name(1) == "Page 2"


def test_names_follow_moves_and_persist(tmp_path, pdf_bytes):
    d = PdfDocument.from_bytes(pdf_bytes)
    d.history.push(RenamePage(0, "Couverture"))
    d.history.push(MovePages([0], 4))
    assert [d.page_name(i) for i in range(4)] == ["Page 1", "Page 2", "Page 3", "Couverture"]
    target = tmp_path / "out.pdf"
    d.save(str(target))
    assert not d.is_modified
    reloaded = PdfDocument.open(str(target))
    assert reloaded.page_name(3) == "Couverture"
    assert reloaded.page_name(0) == "Page 1"
    assert page_texts(reloaded)[3] == "Contenu 1"


def test_cross_document_copy_keeps_name(pdf_bytes):
    a = PdfDocument.from_bytes(pdf_bytes)
    b = PdfDocument.from_bytes(make_pdf(2))
    a.history.push(RenamePage(2, "Annexe"))
    b.history.push(InsertPages(1, a.extract_pages([2])))
    assert b.page_count == 3
    assert b.page_name(1) == "Annexe"
    assert page_texts(b)[1] == "Contenu 3"


def test_replace_document_undo(pdf_bytes):
    d = PdfDocument.from_bytes(make_pdf(2, image=True))
    before = len(d.doc.tobytes())
    d.history.push(ReplaceDocument(compress.compress(d.doc.tobytes(), 20)))
    assert len(d.doc.tobytes()) < before
    d.history.undo()
    assert len(d.doc.tobytes()) == before


def test_estimate_is_monotonic_and_close():
    data = make_pdf(3, image=True)
    sizes = [compress.estimate(data, q)[0] for q in (20, 50, 90)]
    assert sizes[0] <= sizes[1] <= sizes[2] <= len(data)
    real = len(compress.compress(data, 50))
    assert abs(sizes[1] - real) / real < 0.15


def test_estimate_sampled_is_reasonable():
    data = make_pdf(24, image=True)
    est, approx = compress.estimate(data, 40)
    real = len(compress.compress(data, 40))
    assert approx
    assert abs(est - real) / real < 0.25

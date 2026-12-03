import pymupdf
import pytest

from conftest import make_pdf
from pimppdf.annotations import AddAnnot, EditAnnot, annot_spec, find_annot, moved_spec
from pimppdf.commands import CropPages, RotatePages, crop_rect_from_margins
from pimppdf.document import PdfDocument


def doc():
    return PdfDocument.from_bytes(make_pdf(3))


def test_rotate_undo_redo_and_save(tmp_path):
    d = doc()
    d.history.push(RotatePages([0, 2], 90))
    assert [d.doc[i].rotation for i in range(3)] == [90, 0, 90]
    assert d.doc[0].rect.width == pytest.approx(842)
    d.history.push(RotatePages([0], -90))
    assert d.doc[0].rotation == 0
    d.history.undo()
    d.history.undo()
    assert [d.doc[i].rotation for i in range(3)] == [0, 0, 0]
    d.history.redo()
    path = tmp_path / "r.pdf"
    d.save(str(path))
    assert pymupdf.open(path)[2].rotation == 90


def test_crop_margins_keep_visual_sides():
    d = doc()
    page = d.doc[0]
    # top 100 pt: the "Contenu 1" line (y≈72) disappears, left 10 keeps it horizontally
    d.history.push(CropPages({0: crop_rect_from_margins(page, (100, 0, 0, 10))}))
    page = d.doc[0]
    assert page.rect.width == pytest.approx(585) and page.rect.height == pytest.approx(742)
    assert "Contenu" not in page.get_text("text", clip=page.rect)
    d.history.undo()
    assert d.doc[0].rect == pymupdf.Rect(0, 0, 595, 842)
    assert d.doc.xref_get_key(d.doc[0].xref, "CropBox")[0] == "null"


def test_crop_rotated_page_uses_screen_orientation():
    d = doc()
    d.history.push(RotatePages([0], 90))
    rect = crop_rect_from_margins(d.doc[0], (0, 0, 0, 200))  # cut 200 pt on the visible left
    d.history.push(CropPages({0: rect}))
    page = d.doc[0]
    assert page.rect.width == pytest.approx(842 - 200) and page.rect.height == pytest.approx(595)
    # rotated 90° clockwise: the visible left side is the bottom of the unrotated page
    assert page.cropbox.y1 == pytest.approx(842 - 200)


def test_negative_margins_enlarge_up_to_mediabox_and_reset():
    d = doc()
    d.history.push(CropPages({0: crop_rect_from_margins(d.doc[0], (50, 50, 50, 50))}))
    d.history.push(CropPages({0: crop_rect_from_margins(d.doc[0], (-80, -80, -80, -80))}))
    assert d.doc[0].rect == pymupdf.Rect(0, 0, 595, 842)  # clamped to the MediaBox
    d.history.push(CropPages({0: crop_rect_from_margins(d.doc[0], (50, 50, 50, 50))}))
    d.history.push(CropPages({0: None}, "Réinitialiser"))
    assert d.doc[0].rect == pymupdf.Rect(0, 0, 595, 842)
    with pytest.raises(ValueError):
        crop_rect_from_margins(d.doc[0], (500, 0, 500, 0))


def test_trimbox_is_kept_inside_crop():
    d = doc()
    d.doc[0].set_trimbox(pymupdf.Rect(10, 10, 585, 832))
    d.history.push(CropPages({0: pymupdf.Rect(100, 100, 400, 500)}))
    assert d.doc[0].trimbox == pymupdf.Rect(100, 100, 400, 500)
    d.history.undo()
    assert d.doc[0].trimbox == pymupdf.Rect(10, 10, 585, 832)


def test_added_text_survives_crop_then_move():
    d = doc()
    spec = {"kind": "text", "rect": [200, 300, 300, 320], "text": "Note", "fontsize": 12,
            "color": [0, 0, 0], "font": "helv", "align": 0}
    add = AddAnnot(0, spec)
    d.history.push(add)
    d.history.push(CropPages({0: pymupdf.Rect(50, 100, 545, 800)}))
    page = d.doc[0]
    annot = find_annot(page, add.nm)
    current = annot_spec(page, annot)
    # the spec follows the new origin, like the annotation's own rectangle
    assert current["rect"] == pytest.approx([150, 200, 250, 220])
    assert annot.rect.x0 == pytest.approx(150, abs=3)
    d.history.push(EditAnnot(0, add.nm, current, moved_spec(current, 10, 0), "Déplacer"))
    page = d.doc[0]
    annot = find_annot(page, add.nm)
    assert annot.rect.x0 == pytest.approx(160, abs=3)
    d.history.undo()
    d.history.undo()  # uncrop
    page = d.doc[0]
    annot = find_annot(page, add.nm)
    assert annot_spec(page, annot)["rect"] == pytest.approx([200, 300, 300, 320])

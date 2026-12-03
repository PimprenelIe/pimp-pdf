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


def test_signatures_build_and_stamp(tmp_path):
    from pimppdf.signature import image_to_pdf, stamp, strokes_to_pdf, text_to_pdf
    drawn = strokes_to_pdf([[(10, 50), (40, 10), (70, 60), (100, 20)], [(120, 40)]])
    page = pymupdf.open(stream=drawn, filetype="pdf")[0]
    assert 105 < page.rect.width < 130 and page.get_drawings()  # vector strokes, trimmed
    typed = text_to_pdf("Nicolas", None)
    assert "Nicolas" in pymupdf.open(stream=typed, filetype="pdf")[0].get_text()
    # scanned signature: white paper becomes transparent
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 30), False)
    pix.clear_with(255)
    for x in range(10, 50):
        pix.set_pixel(x, 15, (0, 0, 0))
    png = tmp_path / "sig.png"
    pix.save(str(png))
    img = pymupdf.open(stream=image_to_pdf(str(png)), filetype="pdf")[0]
    smask = img.get_images(full=True)[0][1]
    assert smask  # has a transparency mask
    # stamp on a rotated page: the signature reads left to right on screen
    d = PdfDocument.from_bytes(make_pdf(1))
    d.history.push(RotatePages([0], 90))
    out = pymupdf.open(stream=stamp(d.to_bytes(), 0, pymupdf.Rect(100, 100, 300, 160), typed),
                       filetype="pdf")[0]
    line = [b for b in out.get_text("dict")["blocks"] if "Nicolas" in str(b)][0]["lines"][0]
    v = pymupdf.Point(*line["dir"]) * pymupdf.Matrix(out.rotation)
    assert v.x == pytest.approx(1, abs=1e-3)

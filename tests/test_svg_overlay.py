import pymupdf
import pytest

from pimppdf.svg_overlay import MANUAL, OFFSET, SINGLE, page_mapping, parse_ranges, svg_pages

MULTI = b"""<svg xmlns="http://www.w3.org/2000/svg"
  xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
  xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"
  width="210mm" height="297mm" viewBox="0 0 210 297">
  <sodipodi:namedview id="nv">
    <inkscape:page x="0" y="0" width="210" height="297" id="p1"/>
    <inkscape:page x="220" y="0" width="210" height="297" id="p2"/>
    <inkscape:page x="440" y="0" width="148" height="210" id="p3"/>
  </sodipodi:namedview>
  <rect x="10" y="10" width="50" height="20" fill="red"/>
  <rect x="230" y="10" width="50" height="20" fill="blue"/>
</svg>"""


def test_inkscape_pages_in_points():
    pages = svg_pages(MULTI)
    assert len(pages) == 3
    mm = 72 / 25.4
    assert pages[0][0].rect.width == pytest.approx(210 * mm, rel=1e-3)
    assert pages[2][0].rect.width == pytest.approx(148 * mm, rel=1e-3)
    assert pages[2][0].rect.height == pytest.approx(210 * mm, rel=1e-3)
    # page 2 shows its own content (blue rectangle drawn at x=230 user units)
    pix = pages[1][0].get_pixmap(clip=pymupdf.Rect(20 * mm, 15 * mm, 40 * mm, 25 * mm))
    r, g, b = pix.pixel(5, 5)
    assert b > 200 and r < 50


def test_plain_svg_is_one_page():
    pages = svg_pages(b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50"/>')
    assert len(pages) == 1


def test_mappings():
    assert page_mapping(OFFSET, 3, 10, offset=2) == {2: 0, 3: 1, 4: 2}
    assert page_mapping(OFFSET, 3, 3, offset=-1) == {0: 1, 1: 2}
    assert page_mapping(MANUAL, 3, 10, manual="1:3, 3→1, 9:2") == {2: 0, 0: 2}
    assert page_mapping(MANUAL, 3, 10, manual="1:1-3; 2:5") == {0: 0, 1: 0, 2: 0, 4: 1}
    assert page_mapping(SINGLE, 3, 6, single_page=1, ranges="1-2, 5") == {0: 1, 1: 1, 4: 1}
    assert page_mapping(SINGLE, 3, 3, single_page=0) == {0: 0, 1: 0, 2: 0}
    assert parse_ranges("3-1", 5) == [0, 1, 2]
    with pytest.raises(ValueError):
        parse_ranges("a-b", 5)

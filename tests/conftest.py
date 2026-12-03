import os
import sys

import gi
import pymupdf
import pytest

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))


def make_pdf(pages: int = 4, image: bool = False) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), f"Contenu {i + 1}", fontsize=24)
        if image:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 1200, 1200), False)
            for y in range(0, 1200, 4):  # noisy-ish gradient so JPEG has work to do
                for x in range(0, 1200, 40):
                    pix.set_pixel(x, y, ((x * 7 + i) % 256, (y * 3) % 256, (x * y) % 256))
            page.insert_image(pymupdf.Rect(72, 100, 300, 328), pixmap=pix)
    return doc.tobytes()


@pytest.fixture
def pdf_bytes():
    return make_pdf()


def page_texts(document) -> list[str]:
    return [document.doc[i].get_text().strip() for i in range(document.page_count)]

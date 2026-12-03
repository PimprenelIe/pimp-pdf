# SPDX-License-Identifier: AGPL-3.0-or-later
"""Print production helpers working on PDF bytes.

Heavy operations (Ghostscript, content-stream rewriting) are pure functions so
they can run in a worker process.

- Grayscale conversion (vector-preserving, Ghostscript) + ink reduction by
  remapping gray values in content streams and image /Decode arrays.
- Text outlining (Ghostscript -dNoOutputFonts).
- CMYK conversion with an ICC output profile, pure-K text, rich-black fills.
- Analysis: fonts, live text, colour spaces, total area coverage (TAC).
- Page boxes: trim / bleed, crop & registration marks, measurement bar.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field

import pikepdf
import pymupdf

MM = 72 / 25.4
PROFILE_DIRS = ["/usr/share/color/icc", "/usr/local/share/color/icc",
                os.path.expanduser("~/.local/share/color/icc"), "/app/share/color/icc",
                # Flatpak: the host system's profiles (finish-arg --filesystem=host-os:ro)
                "/run/host/usr/share/color/icc"]


# ---- Ghostscript -------------------------------------------------------------
def ghostscript() -> str | None:
    return shutil.which("gs")


def run_gs(data: bytes, args: list[str]) -> bytes:
    gs = ghostscript()
    if not gs:
        raise RuntimeError("Ghostscript (gs) est introuvable. Installez le paquet « ghostscript ».")
    with tempfile.TemporaryDirectory(prefix="pimp-pdf-gs-") as tmp:
        src, dst = os.path.join(tmp, "in.pdf"), os.path.join(tmp, "out.pdf")
        with open(src, "wb") as fh:
            fh.write(data)
        cmd = [gs, "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER", "-sDEVICE=pdfwrite",
               "-dCompatibilityLevel=1.7", "-dAutoRotatePages=/None", "-dPreserveAnnots=true",
               *args, f"-sOutputFile={dst}", src]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not os.path.exists(dst):
            raise RuntimeError("Ghostscript a échoué :\n" + (proc.stderr or proc.stdout)[-2000:])
        with open(dst, "rb") as fh:
            return fh.read()


def cmyk_profiles() -> list[tuple[str, str]]:
    """Installed CMYK output profiles → [(label, path)]."""
    found: dict[str, str] = {}
    for base in PROFILE_DIRS:
        for path in glob.glob(os.path.join(base, "**", "*.ic[cm]"), recursive=True):
            name = os.path.basename(path)
            upper = name.upper()
            if any(k in upper for k in ("FOGRA", "GRACOL", "SWOP", "IFRA", "PSO", "ISOCOATED",
                                        "COATED", "UNCOATED", "SNAP", "CMYK")):
                found.setdefault(os.path.splitext(name)[0].replace("_", " "), path)
    gs_dir = (glob.glob("/usr/share/ghostscript/*/iccprofiles/default_cmyk.icc")
              or glob.glob("/app/share/ghostscript/*/iccprofiles/default_cmyk.icc"))
    if gs_dir:
        found.setdefault("Ghostscript CMYK par défaut", gs_dir[0])
    order = lambda item: (0 if "FOGRA39" in item[0].upper() else 1, item[0])  # noqa: E731
    return sorted(found.items(), key=order)


# ---- content stream helpers --------------------------------------------------
def _numbers(operands) -> list[float] | None:
    out = []
    for op in operands:
        if isinstance(op, (int, float)) or type(op).__name__ == "Decimal":
            out.append(float(op))
        else:
            try:
                out.append(float(op))
            except (TypeError, ValueError):
                return None
    return out


def _each_content(pdf: pikepdf.Pdf):
    """Yield (owner, is_page) for every page and every form XObject (once)."""
    seen = set()

    def forms(resources):
        if resources is None or "/XObject" not in resources:
            return
        for _name, xobj in resources.XObject.items():
            key = xobj.objgen
            if key in seen or xobj.get("/Subtype") != "/Form":
                continue
            seen.add(key)
            yield xobj
            yield from forms(xobj.get("/Resources"))

    for page in pdf.pages:
        yield page, True
        yield from ((f, False) for f in forms(page.obj.get("/Resources")))


def _rewrite(owner, is_page: bool, pdf: pikepdf.Pdf, transform) -> None:
    instructions = pikepdf.parse_content_stream(owner)
    new = transform(instructions)
    if new is None:
        return
    data = pikepdf.unparse_content_stream(new)
    if is_page:
        owner.obj.Contents = pdf.make_stream(data)
    else:
        owner.write(data)


def _images(pdf: pikepdf.Pdf):
    seen = set()
    for page in pdf.pages:
        stack = [page.obj.get("/Resources")]
        while stack:
            res = stack.pop()
            if res is None or "/XObject" not in res:
                continue
            for _n, xobj in res.XObject.items():
                if xobj.objgen in seen:
                    continue
                seen.add(xobj.objgen)
                if xobj.get("/Subtype") == "/Image":
                    yield xobj
                elif xobj.get("/Subtype") == "/Form":
                    stack.append(xobj.get("/Resources"))


def _gray_components(cs) -> int | None:
    """Number of components when the image colour space is gray-like."""
    if cs is None:
        return None
    if cs == "/DeviceGray" or cs == "/CalGray":
        return 1
    if isinstance(cs, pikepdf.Array) and len(cs) >= 2 and cs[0] == "/ICCBased":
        return 1 if int(cs[1].get("/N", 0)) == 1 else None
    if isinstance(cs, pikepdf.Array) and cs[0] == "/CalGray":
        return 1
    return None


# ---- grayscale + ink reduction ---------------------------------------------
def to_gray(data: bytes) -> bytes:
    return run_gs(data, ["-sColorConversionStrategy=Gray", "-dProcessColorModel=/DeviceGray"])


def reduce_ink(data: bytes, ink: float) -> bytes:
    """Lighten every gray value: v' = 1 - (1 - v) * ink  (ink = 1 keeps the black)."""
    ink = max(0.05, min(1.0, ink))
    if ink >= 0.999:
        return data
    f = lambda v: 1 - (1 - v) * ink  # noqa: E731
    pdf = pikepdf.open(_bio(data))

    def transform(instructions):
        out, changed = [], False
        for operands, operator in instructions:
            op = str(operator)
            if op in ("g", "G", "sc", "SC", "scn", "SCN"):
                nums = _numbers(operands)
                if nums is not None and len(nums) == 1:
                    operands = [round(f(nums[0]), 4)]
                    changed = True
            out.append((operands, operator))
        return out if changed else None

    for owner, is_page in _each_content(pdf):
        _rewrite(owner, is_page, pdf, transform)
    for image in _images(pdf):
        if image.get("/ImageMask", False) or _gray_components(image.get("/ColorSpace")) != 1:
            continue
        d0, d1 = (float(x) for x in image.get("/Decode", [0, 1]))
        # compose existing decode with v' = (1 - ink) + ink * v
        image.Decode = pikepdf.Array([round((1 - ink) + ink * d0, 4), round((1 - ink) + ink * d1, 4)])
    return _save(pdf)


def grayscale(data: bytes, ink: float = 1.0) -> bytes:
    return reduce_ink(to_gray(data), ink)


# ---- text outlining / CMYK / black -------------------------------------------
def outline_text(data: bytes) -> bytes:
    return run_gs(data, ["-dNoOutputFonts"])


def to_cmyk(data: bytes, profile: str | None = None) -> bytes:
    args = ["-sColorConversionStrategy=CMYK", "-dProcessColorModel=/DeviceCMYK"]
    if profile:
        # -dSAFER only reads files it is explicitly allowed to
        args += [f"--permit-file-read={profile}", f"-sOutputICCProfile={profile}"]
    return run_gs(data, args)


RICH_BLACK = (0.4, 0.3, 0.3, 1.0)


def _near_black(c, m, y, k) -> bool:
    return k >= 0.7 and min(c, m, y) >= 0.35 or (k >= 0.98 and max(c, m, y) > 0.01)


def fix_blacks(data: bytes, text_pure_k: bool = True, rich_black_fills: bool = False) -> bytes:
    """Near-black CMYK: text → 0/0/0/100, other fills → rich black (optional)."""
    pdf = pikepdf.open(_bio(data))

    def transform(instructions):
        out, changed, in_text = [], False, False
        current = None  # last fill colour (cmyk tuple)
        for operands, operator in instructions:
            op = str(operator)
            if op == "BT":
                in_text = True
                out.append((operands, operator))
                if text_pure_k and current and _near_black(*current):
                    out.append(([0, 0, 0, 1], pikepdf.Operator("k")))
                    changed = True
                continue
            if op == "ET":
                in_text = False
                out.append((operands, operator))
                if text_pure_k and current and _near_black(*current):
                    out.append(([round(v, 4) for v in current], pikepdf.Operator("k")))
                continue
            if op in ("k", "scn", "sc"):
                nums = _numbers(operands)
                if nums is not None and len(nums) == 4:
                    current = tuple(nums)
                    if _near_black(*nums):
                        if in_text and text_pure_k:
                            operands, changed = [0, 0, 0, 1], True
                        elif not in_text and rich_black_fills:
                            operands, changed = list(RICH_BLACK), True
                            current = RICH_BLACK
            out.append((operands, operator))
        return out if changed else None

    for owner, is_page in _each_content(pdf):
        _rewrite(owner, is_page, pdf, transform)
    return _save(pdf)


def _bio(data: bytes):
    import io
    return io.BytesIO(data)


def _save(pdf: pikepdf.Pdf) -> bytes:
    out = _bio(b"")
    pdf.save(out, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
    return out.getvalue()


# ---- analysis ----------------------------------------------------------------
@dataclass
class FontInfo:
    name: str
    type: str
    embedded: bool
    subset: bool
    pages: list[int] = field(default_factory=list)


@dataclass
class Report:
    fonts: list[FontInfo]
    text_pages: list[int]          # pages with live (non outlined) text
    color_spaces: dict[str, list[int]]  # "RGB" / "CMYK" / "Gris" / "Ton direct" → pages
    tac_max: float                 # % (max total ink, sampled)
    tac_over: dict[int, float]     # page → % of area above the limit
    page_count: int


def _content_spaces(page: pikepdf.Page) -> set[str]:
    spaces = set()
    try:
        for operands, operator in pikepdf.parse_content_stream(page):
            op = str(operator)
            if op in ("rg", "RG"):
                spaces.add("RGB")
            elif op in ("k", "K"):
                spaces.add("CMYK")
            elif op in ("g", "G"):
                spaces.add("Gris")
    except pikepdf.PdfError:
        pass
    res = page.obj.get("/Resources")
    if res is not None and "/ColorSpace" in res:
        for _n, cs in res.ColorSpace.items():
            if isinstance(cs, pikepdf.Array) and cs[0] in ("/Separation", "/DeviceN"):
                spaces.add("Ton direct")
    return spaces


def _tac(page: pymupdf.Page, limit: float) -> tuple[float, float]:
    import numpy as np
    pix = page.get_pixmap(colorspace=pymupdf.csCMYK, dpi=30, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 4)
    total = arr.astype(np.uint16).sum(axis=2) / 255 * 100
    return float(total.max()), float((total > limit).mean() * 100)


def analyse(data: bytes, tac_limit: float = 300) -> Report:
    doc = pymupdf.open(stream=data, filetype="pdf")
    pdf = pikepdf.open(_bio(data))
    fonts: dict[str, FontInfo] = {}
    text_pages, spaces = [], {}
    tac_max, tac_over = 0.0, {}
    for i in range(doc.page_count):
        page = doc[i]
        for xref, ext, ftype, basefont, _name, _enc, *_ in page.get_fonts(full=True):
            key = basefont or f"xref {xref}"
            info = fonts.get(key)
            if info is None:
                subset = len(basefont) > 7 and basefont[6] == "+"
                info = fonts[key] = FontInfo(basefont[7:] if subset else basefont, ftype,
                                             ext not in ("n/a", ""), subset)
            if i + 1 not in info.pages:
                info.pages.append(i + 1)
        if page.get_text("text").strip():
            text_pages.append(i + 1)
        found = _content_spaces(pdf.pages[i])
        for img in page.get_images(full=True):
            cs = img[5] or ""
            if "RGB" in cs:
                found.add("RGB")
            elif "CMYK" in cs:
                found.add("CMYK")
            elif "Gray" in cs:
                found.add("Gris")
            elif cs.startswith(("Separation", "DeviceN")):
                found.add("Ton direct")
        for name in found:
            spaces.setdefault(name, []).append(i + 1)
        peak, over = _tac(page, tac_limit)
        tac_max = max(tac_max, peak)
        if over > 0.05:
            tac_over[i + 1] = over
    return Report(sorted(fonts.values(), key=lambda f: (f.embedded, f.name)), text_pages,
                  spaces, tac_max, tac_over, doc.page_count)


# ---- page boxes ---------------------------------------------------------------
def _box(page_obj, name):
    box = page_obj.get(name)
    return [float(v) for v in box] if box is not None else None


def _trim(page_obj) -> list[float]:
    return (_box(page_obj, "/TrimBox") or _box(page_obj, "/CropBox")
            or _box(page_obj, "/MediaBox"))


def _expand(box, d):
    return [box[0] - d, box[1] - d, box[2] + d, box[3] + d]


def set_bleed(data: bytes, bleed_mm: float, scale_content: bool = False) -> bytes:
    """Declare TrimBox/BleedBox, enlarging the page by the bleed on every side.

    The artwork is not extended; with ``scale_content`` it is scaled up (centred)
    so that it covers the bleed area.
    """
    pdf = pikepdf.open(_bio(data))
    b = bleed_mm * MM
    for page in pdf.pages:
        obj = page.obj
        trim = _trim(obj)
        bleed = _expand(trim, b)
        if scale_content and b > 0:
            w, h = trim[2] - trim[0], trim[3] - trim[1]
            s = max((w + 2 * b) / w, (h + 2 * b) / h)
            cx, cy = (trim[0] + trim[2]) / 2, (trim[1] + trim[3]) / 2
            page.contents_add(pdf.make_stream(
                f"q {s:.5f} 0 0 {s:.5f} {cx - s * cx:.4f} {cy - s * cy:.4f} cm\n".encode()), prepend=True)
            page.contents_add(pdf.make_stream(b"\nQ\n"), prepend=False)
        obj.TrimBox = pikepdf.Array(trim)
        obj.BleedBox = pikepdf.Array(bleed)
        obj.MediaBox = pikepdf.Array(bleed)
        if "/CropBox" in obj:
            del obj["/CropBox"]
        if "/ArtBox" in obj:
            del obj["/ArtBox"]
    return _save(pdf)


@dataclass
class MarkOptions:
    crop: bool = True
    registration: bool = True
    bar_cm: float = 10.0       # 0 = no measurement bar
    color_bar: bool = False
    page_label: bool = True
    bleed_mm: float = 3.0      # used when the page has no BleedBox yet
    margin_mm: float = 15.0    # space around the bleed for the marks


def _circle(cx, cy, r) -> str:
    k = 0.5523 * r
    return (f"{cx + r:.3f} {cy:.3f} m "
            f"{cx + r:.3f} {cy + k:.3f} {cx + k:.3f} {cy + r:.3f} {cx:.3f} {cy + r:.3f} c "
            f"{cx - k:.3f} {cy + r:.3f} {cx - r:.3f} {cy + k:.3f} {cx - r:.3f} {cy:.3f} c "
            f"{cx - r:.3f} {cy - k:.3f} {cx - k:.3f} {cy - r:.3f} {cx:.3f} {cy - r:.3f} c "
            f"{cx + k:.3f} {cy - r:.3f} {cx + r:.3f} {cy - k:.3f} {cx + r:.3f} {cy:.3f} c S\n")


def _text(x, y, size, text) -> str:
    safe = text.encode("latin-1", "replace").decode("latin-1")
    safe = safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"BT /PimpHelv {size} Tf {x:.3f} {y:.3f} Td ({safe}) Tj ET\n"


def marks_stream(trim, bleed, opts: MarkOptions, label: str) -> str:
    x0, y0, x1, y1 = trim
    bx0, by0, bx1, by1 = bleed
    reg = "1 1 1 1 K 1 1 1 1 k"  # registration colour (prints on every plate)
    out = ["q 0.25 w 0 J", reg]
    gap, length = 2 * MM, 6 * MM
    if opts.crop:
        for x, sx in ((x0, -1), (x1, 1)):
            for y, sy in ((y0, -1), (y1, 1)):
                # horizontal mark (outside the bleed, aligned on the trim y)
                hx = (bx0 if sx < 0 else bx1) + sx * gap
                out.append(f"{hx:.3f} {y:.3f} m {hx + sx * length:.3f} {y:.3f} l S")
                vy = (by0 if sy < 0 else by1) + sy * gap
                out.append(f"{x:.3f} {vy:.3f} m {x:.3f} {vy + sy * length:.3f} l S")
    if opts.registration:
        r, cross = 2.5 * MM, 4 * MM
        off = gap + length / 2
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        for px, py in ((cx, by1 + off), (cx, by0 - off), (bx0 - off, cy), (bx1 + off, cy)):
            out.append(_circle(px, py, r))
            out.append(_circle(px, py, r / 2))
            out.append(f"{px - cross:.3f} {py:.3f} m {px + cross:.3f} {py:.3f} l S "
                       f"{px:.3f} {py - cross:.3f} m {px:.3f} {py + cross:.3f} l S")
    if opts.bar_cm > 0:
        cm = 10 * MM
        width = min(opts.bar_cm, int((x1 - x0) / cm)) * cm
        n = int(round(width / cm))
        bx = (x0 + x1) / 2 - width / 2
        by = by0 - gap - length - 4 * MM
        out.append("0 0 0 1 K 0 0 0 1 k 0.4 w")
        out.append(f"{bx:.3f} {by:.3f} m {bx + width:.3f} {by:.3f} l S")
        for k in range(2 * n + 1):
            x = bx + k * cm / 2
            tick = 2.5 * MM if k % 2 == 0 else 1.2 * MM
            out.append(f"{x:.3f} {by:.3f} m {x:.3f} {by + tick:.3f} l S")
        out.append(_text(bx + width + 1.5 * MM, by - 0.5, 6, f"{n} cm"))
        # vertical bar on the left side to check the height
        height = min(opts.bar_cm, int((y1 - y0) / cm)) * cm
        m = int(round(height / cm))
        vx = bx0 - gap - length - 4 * MM
        vy = (y0 + y1) / 2 - height / 2
        out.append(f"{vx:.3f} {vy:.3f} m {vx:.3f} {vy + height:.3f} l S")
        for k in range(2 * m + 1):
            y = vy + k * cm / 2
            tick = 2.5 * MM if k % 2 == 0 else 1.2 * MM
            out.append(f"{vx:.3f} {y:.3f} m {vx + tick:.3f} {y:.3f} l S")
        out.append(_text(vx - 2 * MM, vy + height + 1.5 * MM, 6, f"{m} cm"))
        out.append("0.25 w " + reg)
    if opts.color_bar:
        size = 4 * MM
        patches = [(1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0), (0, 0, 0, 1),
                   (1, 1, 0, 0), (0, 1, 1, 0), (1, 0, 1, 0), (0, 0, 0, 0.5)]
        px = x0
        py = by1 + gap + length + 2 * MM
        for c, m_, y_, k in patches:
            out.append(f"{c} {m_} {y_} {k} k {px:.3f} {py:.3f} {size:.3f} {size:.3f} re f")
            px += size
        out.append(reg)
    if opts.page_label and label:
        out.append(_text(bx0, by1 + gap + length + 7 * MM if opts.color_bar else by1 + gap + 1,
                         6, label))
    out.append("Q")
    return "\n".join(out) + "\n"


def add_marks(data: bytes, opts: MarkOptions, name: str = "") -> bytes:
    pdf = pikepdf.open(_bio(data))
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                BaseFont=pikepdf.Name.Helvetica,
                                                Encoding=pikepdf.Name.WinAnsiEncoding))
    total = len(pdf.pages)
    for i, page in enumerate(pdf.pages):
        obj = page.obj
        trim = _trim(obj)
        bleed = _box(obj, "/BleedBox") or _expand(trim, opts.bleed_mm * MM)
        outer = _expand(bleed, opts.margin_mm * MM)
        label = f"{name}  -  page {i + 1}/{total}" if name else f"page {i + 1}/{total}"
        page.contents_add(pdf.make_stream(b"q\n"), prepend=True)
        page.contents_add(pdf.make_stream(b"\nQ\n" + marks_stream(trim, bleed, opts, label).encode()),
                          prepend=False)
        resources = obj.get("/Resources")
        if resources is None:
            obj.Resources = resources = pikepdf.Dictionary()
        if "/Font" not in resources:
            resources.Font = pikepdf.Dictionary()
        resources.Font.PimpHelv = font
        obj.TrimBox = pikepdf.Array(trim)
        obj.BleedBox = pikepdf.Array(bleed)
        obj.MediaBox = pikepdf.Array(outer)
        for key in ("/CropBox", "/ArtBox"):
            if key in obj:
                del obj[key]
    return _save(pdf)


# ---- boxes for the on-screen guides -------------------------------------------
def page_guides(page: pymupdf.Page) -> dict[str, pymupdf.Rect]:
    """Trim / bleed boxes in the rendered page's coordinates (top-left origin)."""
    crop = page.cropbox
    out = {}
    for name, rect in (("trim", page.trimbox), ("bleed", page.bleedbox)):
        r = pymupdf.Rect(rect) - (crop.x0, crop.y0, crop.x0, crop.y0)
        out[name] = r * page.rotation_matrix if page.rotation else r
    return out


# ---- worker entry points (picklable) -------------------------------------------
def grayscale_preview(data: bytes, page: int, ink: float, dpi: int = 60) -> tuple[int, int, int, bytes]:
    """Convert one page and return its rendering (w, h, stride, RGB samples)."""
    doc = pymupdf.open(stream=data, filetype="pdf")
    single = pymupdf.open()
    single.insert_pdf(doc, from_page=page, to_page=page)
    out = pymupdf.open(stream=grayscale(single.tobytes(), ink), filetype="pdf")
    pix = out[0].get_pixmap(dpi=dpi, alpha=False)
    return pix.width, pix.height, pix.stride, bytes(pix.samples)


def apply_blacks(data: bytes, text_pure_k: bool, rich_black_fills: bool) -> bytes:
    return fix_blacks(data, text_pure_k, rich_black_fills)

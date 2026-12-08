# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apply corrections made in the Markdown transcription back to the PDF page.

Local corrections only (words, sentences): the edited Markdown is compared
word by word with the original transcription; each changed passage is found
on the page, the lines from there to the end of the paragraph are erased
(redaction, text only) and re-typeset in the same place, re-flowed, each word
keeping the size, colour, weight and slant of the word it comes from.

Embedded fonts are usually subsets that lack the new glyphs, so a metric-
compatible font is used instead (Liberation Sans / Serif / Mono when installed,
otherwise the PDF standard fonts).
"""

from __future__ import annotations

import difflib
import re
import shutil
import statistics
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache

import pymupdf

from . import stream_edit, transcribe

FLAG_ITALIC, FLAG_SERIF, FLAG_MONO, FLAG_BOLD = 2, 4, 8, 16
MIN_SHRINK = 0.8    # smallest font scale accepted to fit a longer text


# ---- tokens ------------------------------------------------------------------------
def md_tokens(md: str) -> list[str]:
    """Plain words of a Markdown text (markup, tables and rules removed)."""
    words: list[str] = []
    for line in md.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("|") or re.fullmatch(r"-{3,}|`{3}.*", stripped):
            continue
        stripped = re.sub(r"^#{1,6}\s+", "", stripped)
        stripped = re.sub(r"^(?:[-*+•]|\d{1,3}[.)])\s+", "", stripped)
        stripped = stripped.replace("<br>", " ")
        stripped = re.sub(r"(\*\*\*|\*\*|\*|`)", "", stripped)
        words.extend(stripped.split())
    return words


def _norm(word: str) -> str:
    return re.sub(r"[‘’']", "'", word).lower()


# ---- fonts -----------------------------------------------------------------------------
@dataclass(frozen=True)
class Style:
    family: str          # sans | serif | mono
    bold: bool
    italic: bool
    size: float
    color: tuple[float, float, float]


BASE14 = {"sans": ("helv", "hebo", "heit", "hebi"), "serif": ("tiro", "tibo", "tiit", "tibi"),
          "mono": ("cour", "cobo", "coit", "cobi")}
LIBERATION = {"sans": "Liberation Sans", "serif": "Liberation Serif", "mono": "Liberation Mono"}


@lru_cache(maxsize=None)
def _font_file(family: str, bold: bool, italic: bool) -> str | None:
    """Unicode, metric-compatible substitute (Liberation) when installed."""
    if shutil.which("fc-match") is None:
        return None
    pattern = LIBERATION[family] + (":bold" if bold else "") + (":italic" if italic else "")
    try:
        out = subprocess.run(["fc-match", "-f", "%{family}\n%{file}", pattern],
                             capture_output=True, text=True, timeout=5).stdout.split("\n")
    except (OSError, subprocess.SubprocessError):
        return None
    return out[1] if len(out) > 1 and LIBERATION[family] in out[0] and out[1] else None


def _font_args(style: Style) -> dict:
    path = _font_file(style.family, style.bold, style.italic)
    if path:
        name = f"Pimp{style.family[:2]}{'B' if style.bold else ''}{'I' if style.italic else ''}"
        return {"fontfile": path, "fontname": name}
    return {"fontname": BASE14[style.family][(1 if style.bold else 0) + (2 if style.italic else 0)]}


@lru_cache(maxsize=None)
def _measure_font(family: str, bold: bool, italic: bool) -> pymupdf.Font:
    path = _font_file(family, bold, italic)
    if path:
        return pymupdf.Font(fontfile=path)
    return pymupdf.Font(BASE14[family][(1 if bold else 0) + (2 if italic else 0)])


def _width(text: str, style: Style, scale: float) -> float:
    return _measure_font(style.family, style.bold, style.italic).text_length(
        text, fontsize=style.size * scale)


def _style(span: dict) -> Style:
    name = span["font"].lower()
    flags = span["flags"]
    if flags & FLAG_MONO or "mono" in name or "courier" in name:
        family = "mono"
    elif flags & FLAG_SERIF or "times" in name or ("serif" in name and "sans" not in name):
        family = "serif"
    else:
        family = "sans"
    c = span["color"]
    return Style(family, bool(flags & FLAG_BOLD) or "bold" in name or "black" in name,
                 bool(flags & FLAG_ITALIC) or "italic" in name or "oblique" in name,
                 round(span["size"], 2),
                 ((c >> 16 & 255) / 255, (c >> 8 & 255) / 255, (c & 255) / 255))


# ---- page model -------------------------------------------------------------------------
@dataclass
class PageLine:
    bbox: pymupdf.Rect
    right: float                 # right edge of its column: room to re-flow into
    origin: pymupdf.Point        # baseline start
    style: Style                 # main style of the line (for new lines)
    block: int = 0               # paragraph number (re-flow stays inside it)
    words: list[tuple[str, Style]] = field(default_factory=list)
    xs: list[float] = field(default_factory=list)   # left edge of each word


def _page_lines(page: pymupdf.Page) -> list[PageLine]:
    """Text lines in reading order (same order as the transcription), word styles kept."""
    dict_lines = {}
    for b in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
        for ln in b.get("lines", []):
            spans = [s for s in ln["spans"] if s["text"].strip()]
            if spans:
                dict_lines[tuple(round(v, 1) for v in ln["bbox"])] = spans
    words = page.get_text("words", sort=False)
    blocks = transcribe.reading_order(transcribe._extract(page, tables=False))

    def column_right(block) -> float:
        # blocks starting at the same x: their usual right edge is the column's
        same = [b.bbox[2] for b in blocks if abs(b.bbox[0] - block.bbox[0]) < 5]
        return max(block.bbox[2], statistics.median(same)) if same else block.bbox[2]

    lines: list[PageLine] = []
    paragraphs = [(block, para) for block in blocks for para in transcribe._split_paragraphs(block.lines)]
    for para_no, (block, para) in enumerate(paragraphs):
        right = column_right(block)
        for line in para:
            spans = dict_lines.get(tuple(round(v, 1) for v in line.bbox))
            if spans is None:
                continue
            bbox = pymupdf.Rect(line.bbox)
            inside = sorted((w for w in words if bbox.contains(
                pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2))), key=lambda w: w[0])
            styled, xs = [], []
            for w in inside:
                centre = pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2)
                span = next((s for s in spans if pymupdf.Rect(s["bbox"]).contains(centre)),
                            max(spans, key=lambda s: len(s["text"])))
                styled.append((w[4], _style(span)))
                xs.append(w[0])
            main = _style(max(spans, key=lambda s: len(s["text"])))
            lines.append(PageLine(bbox, right, pymupdf.Point(spans[0]["origin"]), main,
                                  para_no, styled, xs))
    return lines


# ---- layout -------------------------------------------------------------------------------
def _layout(per_line: list[list[tuple[str, Style]]], slots: list[PageLine], scale: float):
    """Keep each line's own words; only words that no longer fit move to the next line.

    Returns (lines, rewritten indices), or None when the last line still overflows.
    """
    out: list[list[tuple[str, Style]]] = []
    rewritten: set[int] = set()
    carry: list[tuple[str, Style]] = []
    for i, slot in enumerate(slots):
        tokens = carry + per_line[i]
        if carry:
            rewritten.add(i)
        room = (slot.right - slot.origin.x) * 1.01  # font substitution measures a hair wider
        used, k = 0.0, 0
        while k < len(tokens):
            text, style = tokens[k]
            w = _width(text, style, scale) + (_width(" ", style, scale) if k else 0)
            if k and used + w > room:
                break
            used += w
            k += 1
        out.append(tokens[:k])
        carry = tokens[k:]
    return (out, rewritten) if not carry else None


def _with_extra_lines(per_line, slots, lines, page_height, max_extra: int = 3):
    """Add lines under the paragraph while the space down to the next text is free."""
    last = slots[-1]
    leading = (slots[-1].origin.y - slots[-2].origin.y) if len(slots) > 1 else last.style.size * 1.25
    left, right = min(s.bbox.x0 for s in slots), last.right
    below = [l.bbox.y0 for l in lines
             if l.bbox.y0 > last.bbox.y1 - 1 and l.bbox.x0 < right and l.bbox.x1 > left]
    limit = min(below, default=page_height * 0.95)
    x = slots[1].origin.x if len(slots) > 1 else slots[0].origin.x
    extra = list(slots)
    for _ in range(max_extra):
        prev = extra[-1]
        origin = pymupdf.Point(x, prev.origin.y + leading)
        bbox = pymupdf.Rect(x, prev.bbox.y0 + leading, right, prev.bbox.y1 + leading)
        if bbox.y1 > limit:
            break
        extra.append(PageLine(bbox, right, origin, last.style, last.block, []))
        result = _layout(per_line + [[] for _ in range(len(extra) - len(per_line))], extra, 1.0)
        if result is not None:
            return result[0], result[1], extra
    return None, set(), slots


def _follow_shapes(page: pymupdf.Page, slot: PageLine, new_end: float) -> None:
    """Highlight and underline of a rewritten line follow its new end.

    Only simple shapes (one rectangle or one line) sitting on the line are touched; if
    anything else overlaps them they are left alone rather than risk losing a background.
    """
    old_end, delta = slot.bbox.x1, new_end - slot.bbox.x1
    if abs(delta) < 0.5:
        return
    drawings = page.get_drawings()

    def pad(r: pymupdf.Rect) -> pymupdf.Rect:
        return pymupdf.Rect(r.x0 + 0.5, r.y0 - 0.3, max(r.x1 - 0.5, r.x0 + 0.6), r.y1 + 0.3)

    mine = []
    for d in drawings:
        r, items = d["rect"], d["items"]
        if (len(items) != 1 or items[0][0] not in ("re", "l") or d["type"] not in ("f", "s")
                or r.x0 < slot.bbox.x0 - 1 or r.x1 > old_end + 6
                or r.y1 < slot.bbox.y0 or r.y0 > slot.bbox.y1 or r.height > slot.bbox.height + 3):
            continue
        if r.x0 >= old_end - 0.5 or r.x1 >= old_end - 1:
            mine.append(d)
    for d in mine:
        zone = pad(d["rect"])
        if any(o is not d and o["rect"].intersects(zone) and all(o is not m for m in mine)
               for o in drawings):
            return
    for d in mine:
        page.add_redact_annot(pad(d["rect"]), fill=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                          graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED,
                          text=pymupdf.PDF_REDACT_TEXT_NONE)
    for d in mine:
        r, kind = d["rect"], d["items"][0][0]
        move = r.x0 >= old_end - 0.5
        x0, x1 = (r.x0 + delta, r.x1 + delta) if move else (r.x0, r.x1 + delta)
        if x1 <= x0:
            continue
        if kind == "re":
            page.draw_rect(pymupdf.Rect(x0, r.y0, x1, r.y1), color=None, fill=d["fill"],
                           fill_opacity=d.get("fill_opacity") or 1)
        else:
            page.draw_line((x0, r.y0), (x1, r.y1), color=d["color"], width=d["width"] or 1,
                           stroke_opacity=d.get("stroke_opacity") or 1)


def _write_justified(page: pymupdf.Page, slot: PageLine, words, scale: float) -> None:
    """Write one line word by word, spread over the whole column width."""
    widths = [_width(text, style, scale) for text, style in words]
    gap = (slot.right - slot.origin.x - sum(widths)) / (len(words) - 1)
    x = slot.origin.x
    for (text, style), w in zip(words, widths):
        page.insert_text((x, slot.origin.y), text, fontsize=style.size * scale, color=style.color,
                         **_font_args(style))
        x += w + gap


def _write(page: pymupdf.Page, slot: PageLine, words, scale: float, justify: bool = False) -> None:
    """Write one line, run by run (consecutive words of the same style)."""
    if justify and len(words) > 1:
        _write_justified(page, slot, words, scale)
        return
    x = slot.origin.x
    runs: list[list] = []
    for text, style in words:
        if runs and runs[-1][1] == style:
            runs[-1][0] += " " + text
        else:
            runs.append([text if not runs else " " + text, style])
    for text, style in runs:
        page.insert_text((x, slot.origin.y), text, fontsize=style.size * scale, color=style.color,
                         **_font_args(style))
        x += _width(text, style, scale)


# ---- main entry point ---------------------------------------------------------------------
def apply_markdown_edit(data: bytes, index: int, original_md: str, edited_md: str
                        ) -> tuple[bytes, dict]:
    """New PDF bytes and a report {"changed": n lines, "warnings": [...]}.

    Worker-process entry point.
    """
    doc = pymupdf.open(stream=data, filetype="pdf")
    page = doc[index]
    if page.rotation:
        raise ValueError("La page est pivotée : remettez-la droite pour modifier son texte.")
    before, after = md_tokens(original_md), md_tokens(edited_md)
    edits = [op for op in difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
             if op[0] != "equal"]
    report = {"changed": 0, "warnings": []}
    if not edits:
        return data, report

    lines = _page_lines(page)
    flat = [(li, wi) for li, line in enumerate(lines) for wi in range(len(line.words))]
    flat_words = [lines[li].words[wi][0] for li, wi in flat]
    matcher = difflib.SequenceMatcher(None, [_norm(w) for w in before],
                                      [_norm(w) for w in flat_words], autojunk=False)
    to_page: dict[int, int] = {}
    for a, b, n in matcher.get_matching_blocks():
        for k in range(n):
            to_page[a + k] = b + k

    def style_of(k: int) -> Style:
        li, wi = flat[k]
        return lines[li].words[wi][1]

    # page word index → new words (with the style they inherit)
    replace: dict[int, list[tuple[str, Style]]] = {}
    insert_after: dict[int, list[tuple[str, Style]]] = {}
    touched: set[int] = set()
    inplace: list[stream_edit.Edit] | None = []
    to_pdf = ~page.transformation_matrix
    def word_edit(first: int, last: int, text: str, alt: stream_edit.Edit | None = None) -> None:
        """Queue «page words first..last → text» for the in-place pass (same line only)."""
        nonlocal inplace
        if inplace is None:
            return
        if flat[first][0] != flat[last][0]:
            inplace = None
            return
        li, wi = flat[first]
        pt = pymupdf.Point(lines[li].xs[wi], lines[li].origin.y) * to_pdf
        inplace.append(stream_edit.Edit(" ".join(flat_words[k] for k in range(first, last + 1)),
                                        text, pt.x, pt.y, alt))

    for tag, i1, i2, j1, j2 in edits:
        new = after[j1:j2]
        if tag == "insert":
            before_k, after_k = to_page.get(i1 - 1), to_page.get(i1)
            if before_k is not None:
                word_edit(before_k, before_k, " ".join([flat_words[before_k], *new]))
            elif after_k is not None:
                word_edit(after_k, after_k, " ".join([*new, flat_words[after_k]]))
            else:
                inplace = None
            anchor = to_page.get(i1 - 1)
            if anchor is not None:
                insert_after.setdefault(anchor, []).extend((w, style_of(anchor)) for w in new)
                touched.add(flat[anchor][0])
                continue
            anchor = to_page.get(i1)
            if anchor is None:
                report["warnings"].append(f"Ajout « {' '.join(new)} » : emplacement introuvable")
                continue
            current = replace.get(anchor, [(flat_words[anchor], style_of(anchor))])
            replace[anchor] = [(w, style_of(anchor)) for w in new] + current
            touched.add(flat[anchor][0])
            continue
        mapped = [to_page.get(i) for i in range(i1, i2)]
        contiguous = None not in mapped and mapped == list(range(mapped[0], mapped[0] + len(mapped)))
        if not contiguous:
            inplace = None
        elif tag == "replace":
            word_edit(mapped[0], mapped[-1], " ".join(new))
        else:  # delete: replace the words and a neighbour by that neighbour alone
            nxt, prv = mapped[-1] + 1, mapped[0] - 1
            line = flat[mapped[0]][0]
            use_next = nxt < len(flat) and flat[nxt][0] == line
            use_prev = prv >= 0 and flat[prv][0] == line
            if not (use_next or use_prev):
                inplace = None
            else:
                alt = None
                if use_next and use_prev:
                    px = pymupdf.Point(lines[line].xs[flat[prv][1]], lines[line].origin.y) * to_pdf
                    alt = stream_edit.Edit(" ".join(flat_words[k] for k in range(prv, mapped[-1] + 1)),
                                           flat_words[prv], px.x, px.y)
                if use_next:
                    word_edit(mapped[0], nxt, flat_words[nxt], alt)
                else:
                    word_edit(prv, mapped[-1], flat_words[prv])
        if None in mapped or mapped != list(range(mapped[0], mapped[0] + len(mapped))):
            report["warnings"].append(f"« {' '.join(before[i1:i2])} » introuvable tel quel sur la page")
            continue
        # each new word takes the style of the old word at the same position
        olds = [style_of(k) for k in mapped]
        replace[mapped[0]] = [(w, olds[min(n, len(olds) - 1)]) for n, w in enumerate(new)]
        for k in mapped[1:]:
            replace[k] = []
        touched.update(flat[k][0] for k in mapped)

    if not touched:
        return data, report

    if inplace is not None:
        if stream_edit.replace_words(doc, page, inplace):
            report["changed"] = len(inplace)
            return doc.tobytes(garbage=3, deflate=True), report
        doc = pymupdf.open(stream=data, filetype="pdf")  # nothing was written: start clean
        page = doc[index]

    # one paragraph at a time: each line keeps its own words, only overflow moves down
    flat_index = {pos: k for k, pos in enumerate(flat)}
    for block in sorted({lines[li].block for li in touched}):
        group = [li for li, line in enumerate(lines) if line.block == block]
        per_line: list[list[tuple[str, Style]]] = []
        for li in group:
            tokens: list[tuple[str, Style]] = []
            for wi, word in enumerate(lines[li].words):
                k = flat_index[(li, wi)]
                tokens.extend(replace.get(k, [word]))
                tokens.extend(insert_after.get(k, []))
            per_line.append(tokens)
        slots = [lines[li] for li in group]
        # justified paragraph: its full lines (all but the last) reach the column edge
        full = slots[:-1]
        justified = bool(full) and all(l.bbox.x1 >= l.right - 1.5 for l in full)
        own = {n for n, li in enumerate(group) if li in touched}
        scale = 1.0
        result = _layout(per_line, slots, scale)
        if result is None:  # prefer extra lines in the free space below the paragraph
            layout, moved, slots = _with_extra_lines(per_line, slots, lines, page.rect.height)
            result = None if layout is None else (layout, moved)
            per_line = per_line + [[] for _ in range(len(slots) - len(per_line))]
        while result is None and scale > MIN_SHRINK:
            scale = round(scale - 0.05, 2)
            result = _layout(per_line, slots, scale)
        if result is None:
            report["warnings"].append(
                f"Texte trop long à partir de « {' '.join(w for w, _ in slots[0].words[:4])}… » : "
                "il déborde à droite")
            result = (per_line, set())  # keep every word rather than lose some
        elif scale < 1:
            report["warnings"].append(f"Taille du texte réduite à {round(scale * 100)} % pour tenir")
        layout, moved = result
        rewrite = sorted(own | moved)
        for n in rewrite:
            words = layout[n]
            if slots[n].words and words and not (justified and n < max(
                    (i for i, w in enumerate(layout) if w), default=0)):
                width = sum(_width(t, st, scale) for t, st in words) + (len(words) - 1) * _width(
                    " ", words[0][1], scale)
                _follow_shapes(page, slots[n], slots[n].origin.x + width)
        for n in rewrite:
            slot = slots[n]
            if not slot.words:
                continue  # new line added below the paragraph
            h = slot.bbox.height
            # vertical centre only: neighbouring lines' glyph boxes overlap this one
            page.add_redact_annot(pymupdf.Rect(slot.bbox.x0, slot.bbox.y0 + h * 0.3,
                                               slot.bbox.x1, slot.bbox.y1 - h * 0.3), fill=False)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
        last_used = max((i for i, words in enumerate(layout) if words), default=0)
        for n in rewrite:
            if layout[n]:
                _write(page, slots[n], layout[n], scale, justify=justified and n < last_used)
        report["changed"] += len(rewrite)
    report["warnings"].insert(0, "Police d'origine remplacée par une police compatible")
    return doc.tobytes(garbage=3, deflate=True), report

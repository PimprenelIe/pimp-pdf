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

from . import transcribe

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
            styled = []
            for w in inside:
                centre = pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2)
                span = next((s for s in spans if pymupdf.Rect(s["bbox"]).contains(centre)),
                            max(spans, key=lambda s: len(s["text"])))
                styled.append((w[4], _style(span)))
            main = _style(max(spans, key=lambda s: len(s["text"])))
            lines.append(PageLine(bbox, right, pymupdf.Point(spans[0]["origin"]), main,
                                  para_no, styled))
    return lines


# ---- layout -------------------------------------------------------------------------------
def _layout(tokens: list[tuple[str, Style]], slots: list[PageLine], scale: float):
    """Fill the slots greedily; None when the text does not fit."""
    out: list[list[tuple[str, Style]]] = [[] for _ in slots]
    k = 0
    for i, slot in enumerate(slots):
        room = slot.right - slot.origin.x
        used = 0.0
        while k < len(tokens):
            text, style = tokens[k]
            w = _width(text, style, scale) + (_width(" ", style, scale) if out[i] else 0)
            if out[i] and used + w > room:
                break
            out[i].append(tokens[k])
            used += w
            k += 1
    return out if k == len(tokens) else None


def _with_extra_lines(tokens, slots, lines, page_height, max_extra: int = 3):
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
        layout = _layout(tokens, extra, 1.0)
        if layout is not None:
            while len(layout) > len(slots) and not layout[-1]:
                layout.pop()
                extra.pop()
            return layout, extra
    return None, slots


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
    for tag, i1, i2, j1, j2 in edits:
        new = after[j1:j2]
        if tag == "insert":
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

    # re-flow area: from the first touched line to the end of its paragraph
    groups: list[list[int]] = []
    for li in sorted(touched):
        if groups and li <= groups[-1][-1]:
            continue
        group = [li]
        while group[-1] + 1 < len(lines) and lines[group[-1] + 1].block == lines[li].block:
            group.append(group[-1] + 1)
        groups.append(group)

    flat_index = {pos: k for k, pos in enumerate(flat)}
    for group in groups:
        tokens: list[tuple[str, Style]] = []
        for li in group:
            for wi, word in enumerate(lines[li].words):
                k = flat_index[(li, wi)]
                tokens.extend(replace.get(k, [word]))
                tokens.extend(insert_after.get(k, []))
        slots = [lines[li] for li in group]
        # justified paragraph: its full lines (all but the last) reach the column edge
        full = [l for l in slots[:-1]]
        justified = bool(full) and all(l.bbox.x1 >= l.right - 1.5 for l in full)
        scale = 1.0
        layout = _layout(tokens, slots, scale)
        if layout is None:  # prefer extra lines in the free space below the paragraph
            layout, slots = _with_extra_lines(tokens, slots, lines, page.rect.height)
        while layout is None and scale > MIN_SHRINK:
            scale = round(scale - 0.05, 2)
            layout = _layout(tokens, slots, scale)
        if layout is None:
            report["warnings"].append(
                f"Texte trop long à partir de « {' '.join(w for w, _ in slots[0].words[:4])}… » : "
                "il déborde à droite")
            layout = [[] for _ in slots]
            layout[0] = tokens  # keep every word rather than lose some
        elif scale < 1:
            report["warnings"].append(f"Taille du texte réduite à {round(scale * 100)} % pour tenir")
        for slot in slots:
            if not slot.words:
                continue  # new line added below the paragraph
            h = slot.bbox.height
            # vertical centre only: neighbouring lines' glyph boxes overlap this one
            page.add_redact_annot(pymupdf.Rect(slot.bbox.x0, slot.bbox.y0 + h * 0.3,
                                               slot.bbox.x1, slot.bbox.y1 - h * 0.3), fill=False)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
        last_used = max((i for i, words in enumerate(layout) if words), default=0)
        for i, (slot, words) in enumerate(zip(slots, layout)):
            if words:
                _write(page, slot, words, scale, justify=justified and i < last_used)
        report["changed"] += len(slots)
    report["warnings"].insert(0, "Police d'origine remplacée par une police compatible")
    return doc.tobytes(garbage=3, deflate=True), report

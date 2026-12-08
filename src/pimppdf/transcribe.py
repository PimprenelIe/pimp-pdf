# SPDX-License-Identifier: AGPL-3.0-or-later
"""Page → Markdown transcription.

- Reading order: recursive column detection (XY-cut on vertical gutters, with
  full-width blocks such as titles splitting the page into sections).
- Paragraphs: lines of a block are joined (layout line breaks are not kept),
  hyphenated words are rejoined, and a paragraph cut by a column/page break is
  merged back when it obviously continues.
- Headings: font size relative to the body text, or short bold lines.
- Lists, inline bold/italic/monospace and tables (PyMuPDF table finder).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

import pymupdf

if hasattr(pymupdf, "no_recommend_layout"):
    pymupdf.no_recommend_layout()  # keep stdout clean (find_tables hint)

BULLETS = "•●◦▪▫■□‣⁃–—-*·"
BULLET_RE = re.compile(rf"^\s*([{re.escape(BULLETS)}]|\(?\d{{1,3}}[.)]|\(?[a-zA-Z][.)])\s+")
ORDERED_RE = re.compile(r"^\s*\(?(\d{1,3})[.)]\s+")
END_PUNCT = tuple(".!?:;…»\"”)")
PAGE_NUMBER_RE = re.compile(r"^\s*(page\s*)?\d+(\s*(/|sur|of)\s*\d+)?\s*$", re.I)

FLAG_ITALIC = 2
FLAG_MONO = 8
FLAG_BOLD = 16


@dataclass
class Span:
    text: str
    size: float
    flags: int
    font: str

    @property
    def bold(self) -> bool:
        return bool(self.flags & FLAG_BOLD) or "bold" in self.font.lower() or "black" in self.font.lower()

    @property
    def italic(self) -> bool:
        return bool(self.flags & FLAG_ITALIC) or "italic" in self.font.lower() or "oblique" in self.font.lower()

    @property
    def mono(self) -> bool:
        return bool(self.flags & FLAG_MONO) or "mono" in self.font.lower() or "courier" in self.font.lower()


@dataclass
class Line:
    spans: list[Span]
    bbox: tuple[float, float, float, float]

    @property
    def text(self) -> str:
        return "".join(s.text for s in self.spans)


@dataclass
class Block:
    bbox: tuple[float, float, float, float]
    lines: list[Line] = field(default_factory=list)
    table_md: str | None = None

    @property
    def x0(self): return self.bbox[0]
    @property
    def y0(self): return self.bbox[1]
    @property
    def x1(self): return self.bbox[2]
    @property
    def y1(self): return self.bbox[3]
    @property
    def width(self): return self.x1 - self.x0

    @property
    def chars(self) -> int:
        return sum(len(line.text) for line in self.lines) if not self.table_md else 200


# ---- extraction ------------------------------------------------------------
def _extract(page: pymupdf.Page, tables: bool = True) -> list[Block]:
    flags = pymupdf.TEXTFLAGS_TEXT | pymupdf.TEXT_DEHYPHENATE
    data = page.get_text("dict", flags=flags, sort=False)
    height = page.rect.height
    blocks: list[Block] = []
    for b in data["blocks"]:
        if b.get("type") != 0:
            continue
        block = Block(tuple(b["bbox"]))
        for ln in b["lines"]:
            spans = [Span(s["text"], round(s["size"], 1), s["flags"], s.get("font", ""))
                     for s in ln["spans"] if s["text"]]
            line = Line(spans, tuple(ln["bbox"]))
            text = line.text.strip()
            if not text:
                continue
            in_margin = line.bbox[1] < height * 0.05 or line.bbox[3] > height * 0.95
            near_edge = line.bbox[1] < height * 0.1 or line.bbox[3] > height * 0.9
            if (in_margin and len(text) < 80) or (near_edge and PAGE_NUMBER_RE.match(text)):
                continue  # running header / footer / page number
            block.lines.append(line)
        if block.lines:
            xs = [l.bbox for l in block.lines]
            block.bbox = (min(r[0] for r in xs), min(r[1] for r in xs),
                          max(r[2] for r in xs), max(r[3] for r in xs))
            blocks.append(block)
    blocks = _merge_row_fragments(blocks)
    return _with_tables(page, blocks) if tables else blocks


def _merge_row_fragments(blocks: list[Block]) -> list[Block]:
    """Put a lone line back into the block that continues it on the same row.

    Text rewritten by an edit is a separate text object, hence a block of its own, even
    though it sits right before the rest of its original line.
    """
    def box(lines):
        xs = [l.bbox for l in lines]
        return (min(r[0] for r in xs), min(r[1] for r in xs),
                max(r[2] for r in xs), max(r[3] for r in xs))

    merged = list(blocks)
    for orphan in blocks:
        if len(orphan.lines) != 1 or orphan.table_md:
            continue
        line = orphan.lines[0]
        height = line.bbox[3] - line.bbox[1]
        best = None
        for other in merged:
            if other is orphan or other.table_md:
                continue
            for n, cand in enumerate(other.lines):
                overlap = min(line.bbox[3], cand.bbox[3]) - max(line.bbox[1], cand.bbox[1])
                if overlap < 0.6 * height:
                    continue
                gap = cand.bbox[0] - line.bbox[2] if line.bbox[0] <= cand.bbox[0] \
                    else line.bbox[0] - cand.bbox[2]
                # a line starting mid-row, right of lines of its own block, continues the row
                indented = any(o.bbox[0] < cand.bbox[0] - height for o in other.lines)
                if gap <= (8 if indented else 1.5) * height and (best is None or gap < best[0]):
                    best = (gap, other, n, line.bbox[0] <= cand.bbox[0])
        if best is None:
            continue
        _gap, other, n, before = best
        other.lines.insert(n if before else n + 1, line)
        other.bbox = box(other.lines)
        merged.remove(orphan)
    return merged


def _with_tables(page: pymupdf.Page, blocks: list[Block]) -> list[Block]:
    try:
        tables = page.find_tables().tables
    except Exception:  # noqa: BLE001 - table detection is best effort
        return blocks
    result = list(blocks)
    for table in tables:
        if table.row_count < 2 or table.col_count < 2:
            continue
        try:
            md = table.to_markdown(clean=True).strip()
            md = re.sub(r"(&lt;br&gt;|<br\s*/?>)", " ", md)
        except Exception:  # noqa: BLE001
            continue
        rect = pymupdf.Rect(table.bbox)
        result = [b for b in result if b.table_md or not rect.contains(
            pymupdf.Point((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2))]
        result.append(Block(tuple(rect), table_md=md))
    return result


# ---- reading order ---------------------------------------------------------
def _find_gutter(blocks: list[Block]) -> float | None:
    """x of a vertical gutter crossed only by wide blocks, with text on both sides."""
    narrow = blocks
    left_edge = min(b.x0 for b in narrow)
    right_edge = max(b.x1 for b in narrow)
    span = right_edge - left_edge
    if span <= 0:
        return None
    wide = {id(b) for b in narrow if b.width > 0.6 * span}
    cols = [b for b in narrow if id(b) not in wide]
    if len(cols) < 2:
        return None
    total = sum(b.chars for b in cols)
    best, best_score = None, 0.0
    for candidate in sorted({b.x1 for b in cols}):
        g = candidate + 0.5
        # A few short blocks (running header, caption…) may cross the gutter:
        # they become section separators in reading_order.
        crossing = [b for b in cols if b.x0 < g < b.x1]
        if any(len(b.lines) > 3 for b in crossing) \
                or sum(b.chars for b in crossing) > 0.1 * total:
            continue
        left = sum(b.chars for b in cols if b.x1 <= g)
        right = sum(b.chars for b in cols if b.x0 >= g)
        if min(left, right) < 0.15 * total:
            continue
        # gap width: distance to the nearest block starting on the right
        starts = [b.x0 for b in cols if b.x0 >= g and b not in crossing]
        gap = (min(starts) - candidate) if starts else 0
        if gap < 4:
            continue
        score = min(left, right) * gap
        if score > best_score:
            best, best_score = g, score
    return best


def _line_height(blocks: list[Block]) -> float:
    heights = sorted(l.bbox[3] - l.bbox[1] for b in blocks for l in b.lines)
    return heights[len(heights) // 2] if heights else 12.0


def reading_order(blocks: list[Block]) -> list[Block]:
    """Order blocks column by column.

    Blocks that cross the gutter, sit above the other column's start, or come
    after the other column has ended (separated by a clear gap) split the page
    into sections; inside a section the left column is read before the right.
    """
    if len(blocks) <= 1:
        return list(blocks)
    gutter = _find_gutter(blocks)
    if gutter is None:
        return sorted(blocks, key=lambda b: (round(b.y0 / 3), b.x0))
    left = [b for b in blocks if b.x1 <= gutter]
    right = [b for b in blocks if b.x0 >= gutter]
    top = {"L": min(b.y0 for b in left), "R": min(b.y0 for b in right)}
    bottom = {"L": max(b.y1 for b in left), "R": max(b.y1 for b in right)}
    line_h = _line_height(blocks)
    last_y1 = {"L": None, "R": None}

    def is_separator(block: Block) -> bool:
        if block.x0 < gutter < block.x1:
            return True
        side = "L" if block.x1 <= gutter else "R"
        other = "R" if side == "L" else "L"
        if block.y1 <= top[other] + 1:
            return True  # above the other column (title, intro…)
        if block.y0 >= bottom[other] - 1:
            prev = last_y1[side]
            if prev is None or block.y0 - prev > 2 * line_h:
                return True  # after both columns ended (new full-width section)
        return False

    ordered: list[Block] = []
    section: list[Block] = []

    def flush():
        if section:
            ordered.extend(reading_order([b for b in section if b.x1 <= gutter]))
            ordered.extend(reading_order([b for b in section if b.x0 >= gutter]))
            section.clear()

    for block in sorted(blocks, key=lambda b: (b.y0, b.x0)):
        separator = is_separator(block)
        if block.x1 <= gutter:
            last_y1["L"] = block.y1
        elif block.x0 >= gutter:
            last_y1["R"] = block.y1
        if separator:
            flush()
            ordered.append(block)
        else:
            section.append(block)
    flush()
    return ordered


# ---- formatting ------------------------------------------------------------
def _body_size(blocks: list[Block]) -> float:
    sizes = Counter()
    for b in blocks:
        for line in b.lines:
            for s in line.spans:
                sizes[s.size] += len(s.text.strip())
    return sizes.most_common(1)[0][0] if sizes else 10.0


def _dominant(block_or_lines) -> tuple[float, float]:
    """(char-weighted dominant size, bold ratio)."""
    lines = block_or_lines
    sizes, bold, total = Counter(), 0, 0
    for line in lines:
        for s in line.spans:
            n = len(s.text.strip())
            sizes[s.size] += n
            total += n
            if s.bold:
                bold += n
    size = sizes.most_common(1)[0][0] if sizes else 0
    return size, (bold / total if total else 0)


def _inline(spans: list[Span], plain: bool = False) -> str:
    """Spans → text with **bold**, *italic*, `code` markers."""
    if plain:
        return "".join(s.text for s in spans)
    out: list[str] = []
    for style, text in _style_runs(spans):
        core = text.strip()
        if not core or not style:
            out.append(text)
            continue
        lead = text[:len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()):]
        mark = {"b": "**", "i": "*", "bi": "***", "m": "`"}[style]
        out.append(f"{lead}{mark}{core}{mark}{trail}")
    return "".join(out)


def _style_runs(spans: list[Span]):
    runs: list[list] = []
    for s in spans:
        style = "m" if s.mono else ("bi" if s.bold and s.italic else "b" if s.bold else "i" if s.italic else "")
        if runs and runs[-1][0] == style:
            runs[-1][1] += s.text
        else:
            runs.append([style, s.text])
    return runs


def _join(parts: list[str]) -> str:
    text = ""
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if not text:
            text = part
        elif text.endswith("-") and part[:1].islower() and not text.endswith(" -"):
            text = text[:-1] + part  # hyphenation left over
        else:
            text += " " + part
    return re.sub(r"[ \t]+", " ", text)


def _code_text(lines: list[Line], block: Block) -> str:
    """Code lines, re-joining the ones the layout wrapped at the block edge."""
    right = max(l.bbox[2] for l in block.lines)
    left = min(l.bbox[0] for l in block.lines)
    char_w = max((l.bbox[2] - l.bbox[0]) / max(len(l.text), 1) for l in lines)
    out = lines[0].text.rstrip()
    for prev, line in zip(lines, lines[1:]):
        wrapped = prev.bbox[2] >= right - 1.5 * char_w and line.bbox[0] <= left + 0.5 * char_w
        out += ("" if wrapped else "\n") + line.text.rstrip()
    return out


LABEL_RE = re.compile(r"^[^:]{1,40}?\s*:")


def _starts_label(prev: Line, line: Line) -> bool:
    """A line opening with a bold “Label :” starts a new field/paragraph."""
    first = line.spans[0] if line.spans else None
    if not first or not first.bold or not first.text.strip():
        return False
    if prev.spans and prev.spans[-1].bold:
        return False  # bold run continuing from the previous line
    return bool(LABEL_RE.match(line.text.strip()))


def _split_paragraphs(lines: list[Line]) -> list[list[Line]]:
    """Split a block's lines where the vertical gap shows a paragraph break."""
    if not lines:
        return []
    groups = [[lines[0]]]
    for prev, line in zip(lines, lines[1:]):
        height = max(prev.bbox[3] - prev.bbox[1], 1)
        gap = line.bbox[1] - prev.bbox[3]
        if gap > 0.7 * height or BULLET_RE.match(line.text) or _starts_label(prev, line):
            groups.append([line])
        else:
            groups[-1].append(line)
    return groups


@dataclass
class Item:
    kind: str  # heading | para | bullet | table
    text: str
    level: int = 0
    ordered: int | None = None


@dataclass
class DocStyle:
    body: float
    levels: dict[float, int]
    running: frozenset[str] = frozenset()  # repeated page headers / footers


EDGE = 0.1  # top / bottom share of the page where running headers live


BAND = 0.065  # tighter band where any recurring line position is a running header


def _edge_keys(line: Line, height: float) -> list[str]:
    """Text key (same header everywhere) and position key (chapter title that varies)."""
    keys = []
    if line.bbox[1] < EDGE * height or line.bbox[3] > (1 - EDGE) * height:
        key = re.sub(r"\d+", "#", " ".join(line.text.split()).lower())
        if len(key) < 120:
            keys.append(key)
    if line.bbox[1] < BAND * height or line.bbox[3] > (1 - BAND) * height:
        y = round(line.bbox[1] / 2)
        keys += [f"@{round(line.bbox[0] / 4)},{y}", f"@>{round(line.bbox[2] / 4)},{y}"]
    return keys


def doc_style(doc: pymupdf.Document, max_pages: int = 60) -> DocStyle:
    """Body size, heading levels and running headers computed over the document."""
    step = max(1, doc.page_count // max_pages)
    blocks: list[Block] = []
    edges: Counter = Counter()
    sampled = 0
    for i in range(0, doc.page_count, step):
        page_blocks = _extract(doc[i], tables=False)  # tables are slow, not needed here
        height = doc[i].rect.height
        blocks += page_blocks
        sampled += 1
        edges.update({k for b in page_blocks for l in b.lines for k in _edge_keys(l, height)})
    body = _body_size(blocks)
    running = frozenset(k for k, n in edges.items() if sampled >= 3 and n >= max(3, 0.3 * sampled))
    return DocStyle(body, _heading_levels(blocks, body), running)


def _drop_running(blocks: list[Block], running: frozenset[str], height: float) -> list[Block]:
    if not running:
        return blocks
    kept = []
    for block in blocks:
        block.lines = [l for l in block.lines
                       if not any(k in running for k in _edge_keys(l, height))]
        if block.lines:
            xs = [l.bbox for l in block.lines]
            block.bbox = (min(r[0] for r in xs), min(r[1] for r in xs),
                          max(r[2] for r in xs), max(r[3] for r in xs))
            kept.append(block)
    return kept


def _heading_levels(blocks: list[Block], body: float) -> dict[float, int]:
    sizes = sorted({_dominant(b.lines)[0] for b in blocks if b.lines
                    and _dominant(b.lines)[0] >= body * 1.15}, reverse=True)
    return {size: min(i + 1, 4) for i, size in enumerate(sizes)}


def _items(blocks: list[Block], style: DocStyle | None = None) -> list[Item]:
    body = style.body if style else _body_size(blocks)
    levels = style.levels if style else _heading_levels(blocks, body)
    bold_level = min(len(levels) + 1, 4)
    items: list[Item] = []
    for block in blocks:
        if block.table_md:
            items.append(Item("table", block.table_md))
            continue
        for lines in _split_paragraphs(block.lines):
            size, bold_ratio = _dominant(lines)
            raw = _join([l.text for l in lines])
            if not raw:
                continue
            bullet = BULLET_RE.match(lines[0].text)
            mono = sum(len(sp.text) for l in lines for sp in l.spans if sp.mono)
            if mono > 0.9 * sum(len(l.text) for l in lines):
                code = _code_text(lines, block)
                if items and items[-1].kind == "code":
                    items[-1].text += "\n" + code
                else:
                    items.append(Item("code", code))
                continue
            if size in levels and len(raw) < 200:
                items.append(Item("heading", _join([l.text for l in lines]), levels[size]))
            elif (bold_ratio > 0.9 and len(raw) < 90 and len(lines) <= 2 and not bullet
                  and not raw.endswith((".", ",", ";")) and size >= body * 0.95):
                items.append(Item("heading", raw, bold_level))
            elif bullet and not _wrapped_paren(items, lines[0].text):
                ordered = ORDERED_RE.match(lines[0].text)
                text = _join([_inline(l.spans) for l in lines])
                text = BULLET_RE.sub("", text, count=1).strip()
                text = re.sub(r"^\*\*\s*\*\*", "", text)
                items.append(Item("bullet", text, ordered=int(ordered.group(1)) if ordered else None))
            else:
                items.append(Item("para", _join([_inline(l.spans, plain=bold_ratio > 0.9)
                                                 for l in lines])))
    return _merge_continuations(items)


def _wrapped_paren(items: list[Item], first_line: str) -> bool:
    """“15) pour…” after “… (difficulté” is a wrapped sentence, not a list item."""
    prev = items[-1] if items else None
    m = re.match(r"^\s*(\d{1,3}|[a-zA-Z])\)\s+(\S)", first_line)
    return bool(m and m.group(2).islower() and prev and prev.kind == "para"
                and prev.text.count("(") > prev.text.count(")"))


def _merge_continuations(items: list[Item]) -> list[Item]:
    merged: list[Item] = []
    for item in items:
        prev = merged[-1] if merged else None
        if (prev and prev.kind == item.kind == "para" and not prev.text.endswith(END_PUNCT)
                and (item.text[:1].islower()
                     or (prev.text.count("(") > prev.text.count(")")
                         and re.match(r"(\d{1,3}|[a-zA-Z])\)\s", item.text)))):
            prev.text = _join([prev.text, item.text])
        else:
            merged.append(item)
    return merged


def _render(items: list[Item]) -> str:
    out: list[str] = []
    for i, item in enumerate(items):
        if item.kind == "heading":
            out.append("#" * item.level + " " + item.text)
        elif item.kind == "code":
            out.append("```\n" + item.text + "\n```")
        elif item.kind == "bullet":
            marker = f"{item.ordered}." if item.ordered is not None else "-"
            line = f"{marker} {item.text}"
            if i > 0 and items[i - 1].kind == "bullet":
                out[-1] += "\n" + line
                continue
            out.append(line)
        else:
            out.append(item.text)
    return "\n\n".join(out).strip() + "\n"


def page_to_markdown(page: pymupdf.Page, style: DocStyle | None = None) -> str:
    blocks = _extract(page)
    if style:
        blocks = _drop_running(blocks, style.running, page.rect.height)
    return _render(_items(reading_order(blocks), style))


def document_to_markdown(doc: pymupdf.Document, pages: list[int] | None = None) -> str:
    pages = range(doc.page_count) if pages is None else pages
    style = doc_style(doc)
    parts = [page_to_markdown(doc[i], style).strip() for i in pages]
    return "\n\n---\n\n".join(p for p in parts if p) + "\n"


def markdown_from_bytes(data: bytes, pages: list[int] | None = None) -> str:
    """Worker-process entry point."""
    return document_to_markdown(pymupdf.open(stream=data, filetype="pdf"), pages)

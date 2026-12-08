"""Search-and-replace of words directly in a page's content stream.

The new word is written with the codes of the font already embedded in the PDF, so it
keeps the same text object, font and selection continuity. The text that follows on the
row (and its highlight / underline) is shifted by the width difference. It works only
when every new character exists in the font subset and the page is written the simple
way LibreOffice / Word do it (one `Td Tf TJ` per text object); otherwise `replace_words`
returns None and the caller falls back to rewriting the lines.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import pymupdf

_NUM = rb"-?\d+(?:\.\d+)?"
_BT = re.compile(rb"BT\s(.*?)\sET", re.S)
_TEXT_BODY = re.compile(
    rb"^\s*(" + _NUM + rb")\s+(" + _NUM + rb")\s+Td\s*/(\w+)\s+(" + _NUM + rb")\s+Tf\s*"
    rb"(?:\[(.*)\]\s*TJ|(<[0-9a-fA-F]*>)\s*Tj)\s*$", re.S)
_ANY_TD = re.compile(rb"(" + _NUM + rb")\s+(" + _NUM + rb")\s+Td")
_TJ_ITEM = re.compile(rb"<([0-9a-fA-F]*)>|(" + _NUM + rb")")
_RECT = re.compile(rb"(" + _NUM + rb")\s+(" + _NUM + rb")\s+(" + _NUM + rb")\s+(" + _NUM
                   + rb")\s+re\s+f\*?")
_RULE = re.compile(rb"1 0 0 1 (" + _NUM + rb") (" + _NUM + rb") cm\s+(.*?)(" + _NUM + rb") ("
                   + _NUM + rb") m (" + _NUM + rb") (" + _NUM + rb") l S", re.S)


@dataclass
class Edit:
    old: str
    new: str
    x: float      # start of the old word, PDF user space
    y: float      # baseline
    alt: "Edit | None" = None   # tried when the old text is not inside one text object


@dataclass
class _Font:
    to_char: dict[int, str]
    to_code: dict[str, int]
    widths: dict[int, float]


@dataclass
class _Run:
    span: tuple[int, int]            # body of the BT … ET block in the stream
    x: float
    y: float
    font: str
    size: float
    entries: list = field(default_factory=list)   # ("c", code) | ("k", kerning)
    raw: tuple = ()                  # original x, y, size text


def _num(text: bytes) -> float:
    return float(text)


def _fmt(value: float) -> bytes:
    return f"{value:.3f}".rstrip("0").rstrip(".").encode()


def _parse_cmap(data: bytes) -> dict[int, str]:
    table: dict[int, str] = {}

    def dst(h: bytes) -> str:
        return bytes.fromhex(h.decode()).decode("utf-16-be")

    for block in re.findall(rb"beginbfchar(.*?)endbfchar", data, re.S):
        for src, out in re.findall(rb"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>", block):
            table[int(src, 16)] = dst(out)
    for block in re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S):
        for lo, hi, out in re.findall(
                rb"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>", block):
            base = dst(out)
            for n in range(int(lo, 16), int(hi, 16) + 1):
                table[n] = base[:-1] + chr(ord(base[-1]) + n - int(lo, 16))
    return table


def _fonts(doc: pymupdf.Document, page: pymupdf.Page) -> dict[str, _Font]:
    fonts: dict[str, _Font] = {}
    for item in page.get_fonts(full=True):
        xref, name = item[0], item[4]
        if doc.xref_get_key(xref, "Subtype")[1] not in ("/TrueType", "/Type1"):
            continue
        kind, value = doc.xref_get_key(xref, "ToUnicode")
        if kind != "xref":
            continue
        to_char = _parse_cmap(doc.xref_stream(int(value.split()[0])) or b"")
        widths_raw = doc.xref_get_key(xref, "Widths")[1]
        first = doc.xref_get_key(xref, "FirstChar")[1]
        if not to_char or not first.isdigit() or not widths_raw.startswith("["):
            continue
        widths = {int(first) + n: float(w)
                  for n, w in enumerate(re.findall(r"-?\d+(?:\.\d+)?", widths_raw))}
        to_code: dict[str, int] = {}
        for code, ch in sorted(to_char.items()):
            to_code.setdefault(ch, code)
        fonts[name] = _Font(to_char, to_code, widths)
    return fonts


def _parse_runs(stream: bytes) -> tuple[list[_Run], list[tuple[float, float]]]:
    """Simple text objects, and the (x, y) of the ones that cannot be edited."""
    runs: list[_Run] = []
    opaque: list[tuple[float, float]] = []
    for m in _BT.finditer(stream):
        body = m.group(1)
        t = _TEXT_BODY.match(body)
        if t is None:
            td = _ANY_TD.search(body)
            if td:
                opaque.append((_num(td.group(1)), _num(td.group(2))))
            continue
        entries: list = []
        if t.group(6) is not None:
            entries = [("c", b) for b in bytes.fromhex(t.group(6)[1:-1].decode())]
        else:
            for hexa, number in _TJ_ITEM.findall(t.group(5)):
                if number:
                    entries.append(("k", _num(number)))
                else:
                    entries.extend(("c", b) for b in bytes.fromhex(hexa.decode()))
        runs.append(_Run(m.span(1), _num(t.group(1)), _num(t.group(2)), t.group(3).decode(),
                         _num(t.group(4)), entries, (t.group(1), t.group(2), t.group(4))))
    return runs, opaque


def _advance(run: _Run, font: _Font, start: int = 0, stop: int | None = None) -> float:
    total = 0.0
    for kind, value in run.entries[start:stop]:
        total += (font.widths.get(value, 0.0) if kind == "c" else -value) * run.size / 1000
    return total


def _body(run: _Run) -> bytes:
    parts, chunk = [], b""
    for kind, value in run.entries:
        if kind == "c":
            chunk += bytes([value])
        else:
            if chunk:
                parts.append(b"<" + chunk.hex().encode() + b">")
                chunk = b""
            parts.append(_fmt(value) if value != int(value) else str(int(value)).encode())
    if chunk:
        parts.append(b"<" + chunk.hex().encode() + b">")
    return (_fmt(run.x) + b" " + _fmt(run.y) + b" Td /" + run.font.encode() + b" "
            + run.raw[2] + b" Tf[" + b"".join(parts) + b"]TJ")


def replace_words(doc: pymupdf.Document, page: pymupdf.Page, edits: list[Edit]) -> bool:
    """Apply every edit in the content stream; False (nothing changed) if any cannot be."""
    contents = page.get_contents()
    if len(contents) != 1:
        return False
    stream = doc.xref_stream(contents[0])
    fonts = _fonts(doc, page)
    runs, opaque = _parse_runs(stream)
    if not fonts or not runs:
        return False
    def chars(run: _Run) -> list[tuple[int, str]]:
        font = fonts.get(run.font)
        if font is None:
            return []
        return [(n, font.to_char.get(v, "�")) for n, (k, v) in enumerate(run.entries)
                if k == "c"]

    shapes_shift: list[tuple[float, float, float, float]] = []  # start, end, delta, y
    def apply(edit: Edit) -> bool | None:
        """True when done, None when the old text is not found, False when it cannot be done."""
        for run in runs:
            font = fonts.get(run.font)
            if font is None or abs(run.y - edit.y) > 1.0:
                continue
            seq = chars(run)
            text = "".join(c for _n, c in seq)
            if "�" in text or len(text) != len(seq):
                continue
            at = text.find(edit.old)
            while at != -1:
                start_x = run.x + _advance(run, font, 0, seq[at][0])
                if abs(start_x - edit.x) <= 2.0:
                    break
                at = text.find(edit.old, at + 1)
            if at == -1:
                continue
            if any(ch not in font.to_code for ch in edit.new):
                return False
            first, last = seq[at][0], seq[at + len(edit.old) - 1][0]
            old_adv = _advance(run, font, first, last + 1)
            new_entries = [("c", font.to_code[ch]) for ch in edit.new]
            new_adv = sum(font.widths.get(c, 0.0) for _k, c in new_entries) * run.size / 1000
            run_end = run.x + _advance(run, font)
            run.entries[first:last + 1] = new_entries
            delta = new_adv - old_adv
            region = (start_x, start_x + old_adv)
            # the text objects that continue the row move with the end of the word
            row = sorted((r for r in runs if r is not run and abs(r.y - run.y) < 0.5
                          and r.x >= region[1] - 0.5), key=lambda r: r.x)
            if any(abs(oy - run.y) < 0.5 and ox >= region[1] - 0.5 for ox, oy in opaque):
                return False
            chain_end = run_end
            for r in row:
                rfont = fonts.get(r.font)
                if rfont is None or r.x - chain_end > 2.5 * run.size:
                    break
                chain_end = r.x + _advance(r, rfont)
                r.x += delta
            shapes_shift.append((region[0], region[1], delta, chain_end + 1e-3, run.y))
            return True
        return None

    for edit in sorted(edits, key=lambda e: (-e.y, -e.x)):
        result = apply(edit)
        if result is None and edit.alt is not None:
            result = apply(edit.alt)
        if not result:
            return False

    # rebuild the stream: edited text objects, then the highlights / underlines
    out = stream
    for run in sorted(runs, key=lambda r: -r.span[0]):
        new = _body(run)
        if new != stream[run.span[0]:run.span[1]]:
            out = out[:run.span[0]] + new + out[run.span[1]:]
    out = _shift_shapes(out, shapes_shift)
    doc.update_stream(contents[0], out)
    return True


def _shift_shapes(stream: bytes, shifts: list[tuple[float, float, float, float, float]]) -> bytes:
    def row(y: float, y0: float, y1: float) -> bool:
        return y0 - 0.5 <= y <= y1 + 0.5

    def fix_rect(m: re.Match) -> bytes:
        x, y, w, h = (_num(m.group(i)) for i in range(1, 5))
        for start, end, delta, chain_end, base in shifts:
            if not row(base, y, y + h):
                continue
            if x <= start + 1 and x + w >= end - 1:
                w += delta
            elif end - 0.5 <= x <= chain_end:
                x += delta
            else:
                continue
            break
        return b" ".join(_fmt(v) for v in (x, y, w, h)) + b" re f" + (b"*" if m.group(0).endswith(b"*") else b"")

    def fix_rule(m: re.Match) -> bytes:
        ox, oy = _num(m.group(1)), _num(m.group(2))
        x1, y1, x2, y2 = (_num(m.group(i)) for i in range(4, 8))
        for start, end, delta, chain_end, base in shifts:
            if abs(oy - base) > 3:
                continue
            if ox + x1 <= start + 1 and ox + x2 >= end - 1:
                x2 += delta
            elif end - 0.5 <= ox + x1 <= chain_end:
                ox += delta
            else:
                continue
            break
        return (b"1 0 0 1 " + _fmt(ox) + b" " + _fmt(oy) + b" cm " + m.group(3) + _fmt(x1) + b" "
                + _fmt(y1) + b" m " + _fmt(x2) + b" " + _fmt(y2) + b" l S")

    return _RULE.sub(fix_rule, _RECT.sub(fix_rect, stream))

"""字体与 ToUnicode CMap：把内容流里的字节码还原成 Unicode。

只做"照表查字"：Type0/Identity-H 用双字节 CID，查 `/ToUnicode` 的 bfchar/bfrange；
简单字体按单字节 + WinAnsi 兜底。查不到的码点**保留为替换符并计数**，
不猜、不跳过——抽取结果里的 `unmapped` 会进入缺口清单。
"""
from __future__ import annotations

import re

from .objects import Name, PdfDocument, Stream, _Keyword, Lexer


class FontMap:
    def __init__(self, *, two_byte: bool, cmap: dict[int, str], base_encoding: str | None):
        self.two_byte = two_byte
        self.cmap = cmap
        self.base_encoding = base_encoding
        self.unmapped = 0
        self.widths: dict[int, float] = {}
        self.default_width = 1000.0

    # -- 解码 ---------------------------------------------------------------
    def decode(self, data: bytes) -> str:
        if self.two_byte:
            out = []
            for i in range(0, len(data) - 1, 2):
                code = (data[i] << 8) | data[i + 1]
                out.append(self._char(code))
            return "".join(out)
        return "".join(self._char(b) for b in data)

    def _char(self, code: int) -> str:
        if code in self.cmap:
            return self.cmap[code]
        if not self.two_byte:
            # 简单字体没有 /ToUnicode 时按单字节编码直读（WinAnsi/latin-1），这是
            # 正确定义而非猜测；只有双字节 CID 查不到映射才算缺口。
            try:
                return bytes([code & 0xFF]).decode("cp1252")
            except UnicodeDecodeError:
                return bytes([code & 0xFF]).decode("latin-1")
        self.unmapped += 1
        return "\ufffd"

    def width(self, text: str, size: float) -> float:
        total = 0.0
        for ch in text:
            w = self.widths.get(ord(ch))
            total += (w if w is not None else self.default_width)
        return total / 1000.0 * size


def _parse_cmap(text: str) -> dict[int, str]:
    table: dict[int, str] = {}

    def to_unicode(hexstr: str) -> str:
        raw = bytes.fromhex(hexstr)
        if len(raw) % 2 == 0:
            try:
                return raw.decode("utf-16-be")
            except UnicodeDecodeError:
                return raw.decode("latin-1")
        return raw.decode("latin-1")

    for block in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            table[int(src, 16)] = to_unicode(dst)

    for block in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for lo, hi, dst in re.findall(
                r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]+>|\[[^\]]*\])", block):
            start, end = int(lo, 16), int(hi, 16)
            if dst.startswith("["):
                items = re.findall(r"<([0-9A-Fa-f]+)>", dst)
                for offset, item in enumerate(items):
                    if start + offset > end:
                        break
                    table[start + offset] = to_unicode(item)
            else:
                base = bytes.fromhex(dst[1:-1])
                for offset in range(end - start + 1):
                    raw = base[:-2] + (int.from_bytes(base[-2:], "big") + offset).to_bytes(2, "big")
                    table[start + offset] = to_unicode(raw.hex())
    return table


def _parse_widths(doc: PdfDocument, font: dict, descendant: dict | None) -> dict[int, float]:
    widths: dict[int, float] = {}
    source = descendant or font
    first = source.get("FirstChar")
    w = doc.resolve(source.get("Widths"))
    if isinstance(first, int) and isinstance(w, list):
        for i, value in enumerate(w):
            v = doc.resolve(value)
            if isinstance(v, (int, float)):
                widths[first + i] = float(v)
    warr = doc.resolve(source.get("W"))
    if isinstance(warr, list):
        i = 0
        while i + 2 <= len(warr):
            start = doc.resolve(warr[i])
            if isinstance(warr[i + 1], list):
                seq = [doc.resolve(x) for x in warr[i + 1]]
                for offset, v in enumerate(seq):
                    if isinstance(start, int) and isinstance(v, (int, float)):
                        widths[start + offset] = float(v)
                i += 2
            else:
                end = doc.resolve(warr[i + 1])
                v = doc.resolve(warr[i + 2]) if i + 2 < len(warr) else None
                if isinstance(start, int) and isinstance(end, int) and isinstance(v, (int, float)):
                    for code in range(start, end + 1):
                        widths[code] = float(v)
                i += 3
    return widths


def load_font_map(doc: PdfDocument, font_ref) -> FontMap:
    font = doc.resolve(font_ref)
    if not isinstance(font, dict):
        return FontMap(two_byte=False, cmap={}, base_encoding=None)

    subtype = str(font.get("Subtype", ""))
    descendant = None
    if subtype == "Type0":
        kids = doc.resolve(font.get("DescendantFonts"))
        if isinstance(kids, list) and kids:
            descendant = doc.resolve(kids[0])

    cmap: dict[int, str] = {}
    to_unicode = doc.resolve(font.get("ToUnicode"))
    if isinstance(to_unicode, Stream):
        try:
            cmap = _parse_cmap(to_unicode.decoded().decode("latin-1"))
        except Exception:                       # noqa: BLE001 - 坏 CMap 不致命
            cmap = {}

    encoding = doc.resolve(font.get("Encoding"))
    two_byte = subtype == "Type0" or str(encoding) in ("Identity-H", "Identity-V")
    base = None
    if isinstance(encoding, (str, Name)):
        base = str(encoding)

    fm = FontMap(two_byte=two_byte, cmap=cmap, base_encoding=base)
    fm.widths = _parse_widths(doc, font, descendant)
    return fm

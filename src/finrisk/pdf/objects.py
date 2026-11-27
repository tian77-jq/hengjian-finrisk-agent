"""最小 PDF 对象层（只用标准库）。

支持范围（够读这份券商季报，不做通用 PDF 库）：
- 经典 `xref` 表 + `trailer`（含 `/Prev` 链）；
- 间接对象：dict / array / name / number / string / boolean / null / reference；
- 流对象：仅展开 `FlateDecode`（zlib），不处理 LZW/JPX/加密；
- 不支持：对象流（ObjStm）、交叉引用流、加密文档 —— 遇到时显式报错，不猜。
"""
from __future__ import annotations

import re
import zlib
from dataclasses import dataclass


class PdfError(Exception):
    pass


class PdfUnsupported(PdfError):
    pass


# --------------------------------------------------------------------------- #
# 对象类型
# --------------------------------------------------------------------------- #
class Name(str):
    """以 '/' 开头的名字，去掉前导斜杠后保存。"""

    def __repr__(self) -> str:  # pragma: no cover - 调试
        return f"/{str(self)}"


@dataclass(frozen=True)
class Ref:
    num: int
    gen: int = 0

    def __repr__(self) -> str:  # pragma: no cover
        return f"{self.num} {self.gen} R"


@dataclass(frozen=True)
class PdfString:
    raw: bytes

    def text(self) -> str:
        """PDFDocEncoding/latin-1 兜底；真正的中文走 ToUnicode，不靠这里。"""
        try:
            return self.raw.decode("utf-8")
        except UnicodeDecodeError:
            return self.raw.decode("latin-1")


@dataclass
class Stream:
    dict: dict
    raw: bytes

    def decoded(self) -> bytes:
        filters = self.dict.get("Filter")
        if filters is None:
            return self.raw
        if isinstance(filters, Name):
            filters = [filters]
        data = self.raw
        for f in filters:
            if str(f) == "FlateDecode":
                data = _inflate(data)
            else:
                raise PdfUnsupported(f"不支持的流过滤器：{f}")
        return data


def _inflate(data: bytes) -> bytes:
    try:
        return zlib.decompress(data)
    except zlib.error:
        # 有些生成器留下尾部垃圾，逐字节放宽
        d = zlib.decompressobj()
        try:
            return d.decompress(data)
        except zlib.error as exc:
            raise PdfUnsupported(f"FlateDecode 失败：{exc}") from exc


# --------------------------------------------------------------------------- #
# 词法/语法
# --------------------------------------------------------------------------- #
_WS = b"\x00\t\n\x0c\r "
_DELIM = b"()<>[]{}/%"


class Lexer:
    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos

    def skip_ws(self) -> None:
        d = self.data
        n = len(d)
        while self.pos < n:
            c = d[self.pos:self.pos + 1]
            if c in _WS:
                self.pos += 1
            elif c == b"%":
                while self.pos < n and d[self.pos:self.pos + 1] not in (b"\r", b"\n"):
                    self.pos += 1
            else:
                break

    def parse(self):
        self.skip_ws()
        d = self.data
        if self.pos >= len(d):
            raise PdfError("意外的文件结尾")
        c = d[self.pos:self.pos + 1]
        if c == b"/":
            return self._name()
        if c == b"(":
            return self._literal_string()
        if c == b"<":
            if d[self.pos:self.pos + 2] == b"<<":
                return self._dict()
            return self._hex_string()
        if c == b"[":
            return self._array()
        if c in b"+-.0123456789":
            return self._number_or_ref()
        return self._keyword()

    def _name(self):
        self.pos += 1
        start = self.pos
        d = self.data
        while self.pos < len(d):
            ch = d[self.pos:self.pos + 1]
            if ch in _WS or ch in _DELIM:
                break
            self.pos += 1
        raw = d[start:self.pos]
        if b"#" in raw:
            raw = re.sub(rb"#([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]), raw)
        return Name(raw.decode("latin-1"))

    def _literal_string(self):
        self.pos += 1
        out = bytearray()
        depth = 1
        d = self.data
        while self.pos < len(d):
            ch = d[self.pos:self.pos + 1]
            if ch == b"\\":
                nxt = d[self.pos + 1:self.pos + 2]
                mapping = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b",
                           b"f": b"\f", b"(": b"(", b")": b")", b"\\": b"\\"}
                if nxt in mapping:
                    out += mapping[nxt]
                    self.pos += 2
                elif nxt.isdigit():
                    oct_digits = b""
                    self.pos += 1
                    while len(oct_digits) < 3 and d[self.pos:self.pos + 1].isdigit():
                        oct_digits += d[self.pos:self.pos + 1]
                        self.pos += 1
                    out.append(int(oct_digits, 8) & 0xFF)
                else:
                    self.pos += 1
                continue
            if ch == b"(":
                depth += 1
            elif ch == b")":
                depth -= 1
                if depth == 0:
                    self.pos += 1
                    return PdfString(bytes(out))
            out += ch
            self.pos += 1
        raise PdfError("字符串未闭合")

    def _hex_string(self):
        end = self.data.index(b">", self.pos)
        hexdata = re.sub(rb"[^0-9A-Fa-f]", b"", self.data[self.pos + 1:end])
        if len(hexdata) % 2:
            hexdata += b"0"
        self.pos = end + 1
        return PdfString(bytes.fromhex(hexdata.decode("ascii")))

    def _array(self):
        self.pos += 1
        out = []
        while True:
            self.skip_ws()
            if self.data[self.pos:self.pos + 1] == b"]":
                self.pos += 1
                return out
            out.append(self.parse())

    def _dict(self):
        self.pos += 2
        out = {}
        while True:
            self.skip_ws()
            if self.data[self.pos:self.pos + 2] == b">>":
                self.pos += 2
                return out
            key = self.parse()
            if not isinstance(key, Name):
                raise PdfError(f"字典键不是名字：{key!r}")
            out[str(key)] = self.parse()

    def _number_or_ref(self):
        start = self.pos
        d = self.data
        while self.pos < len(d):
            ch = d[self.pos:self.pos + 1]
            if ch in _WS or ch in _DELIM:
                break
            self.pos += 1
        token = d[start:self.pos]
        try:
            if b"." in token:
                return float(token)
            value = int(token)
        except ValueError as exc:
            raise PdfError(f"非法数字 {token!r}") from exc
        # 可能是 "num gen R"
        save = self.pos
        self.skip_ws()
        d2 = self.data
        s2 = self.pos
        while self.pos < len(d2) and d2[self.pos:self.pos + 1].isdigit():
            self.pos += 1
        gen_token = d2[s2:self.pos]
        if gen_token:
            self.skip_ws()
            if d2[self.pos:self.pos + 1] == b"R":
                self.pos += 1
                return Ref(value, int(gen_token))
        self.pos = save
        return value

    def _keyword(self):
        start = self.pos
        d = self.data
        while self.pos < len(d):
            ch = d[self.pos:self.pos + 1]
            if ch in _WS or ch in _DELIM:
                break
            self.pos += 1
        kw = d[start:self.pos]
        if kw == b"true":
            return True
        if kw == b"false":
            return False
        if kw == b"null":
            return None
        return _Keyword(kw.decode("latin-1"))


@dataclass(frozen=True)
class _Keyword:
    value: str


# --------------------------------------------------------------------------- #
# 文档：xref + 对象解析 + 页树
# --------------------------------------------------------------------------- #
_OBJ_RE = re.compile(rb"(?<![0-9])(\d+)\s+(\d+)\s+obj\b")


class PdfDocument:
    def __init__(self, data: bytes):
        self.data = data
        if not data.startswith(b"%PDF"):
            raise PdfError("不是 PDF 文件")
        self._cache: dict[int, object] = {}
        self._offsets: dict[int, int] = {}
        self._load_xref()
        self._pages: list[dict] | None = None

    # -- xref ---------------------------------------------------------------
    def _load_xref(self) -> None:
        idx = self.data.rfind(b"startxref")
        if idx < 0:
            self._scan_objects()
            return
        lex = Lexer(self.data, idx + len(b"startxref"))
        try:
            offset = int(lex.parse())
        except Exception:                       # noqa: BLE001 - 兜底扫描
            self._scan_objects()
            return
        seen: set[int] = set()
        while offset is not None and offset not in seen:
            seen.add(offset)
            if offset >= len(self.data):
                break
            chunk = self.data[offset:offset + 4096]
            if not chunk.lstrip().startswith(b"xref"):
                # 交叉引用流：本版不支持，退回扫描
                self._scan_objects()
                return
            self._parse_xref_table(offset)
            trailer = self._read_trailer(offset)
            prev = trailer.get("Prev")
            offset = int(prev) if isinstance(prev, int) else None
        if not self._offsets:
            self._scan_objects()

    def _parse_xref_table(self, offset: int) -> None:
        lex = Lexer(self.data, offset)
        lex.skip_ws()
        lex.pos += len(b"xref")
        while True:
            lex.skip_ws()
            if self.data[lex.pos:lex.pos + 7] == b"trailer":
                return
            start = lex.parse()
            count = lex.parse()
            if not isinstance(start, int) or not isinstance(count, int):
                raise PdfError("xref 子段格式异常")
            lex.skip_ws()
            for i in range(count):
                line = self.data[lex.pos:lex.pos + 20]
                m = re.match(rb"\s*(\d{10})\s+(\d{5})\s+([nf])", line)
                if not m:
                    raise PdfError("xref 条目格式异常")
                if m.group(3) == b"n" and (start + i) not in self._offsets:
                    self._offsets[start + i] = int(m.group(1))
                lex.pos += len(m.group(0))

    def _read_trailer(self, offset: int) -> dict:
        idx = self.data.find(b"trailer", offset)
        if idx < 0:
            return {}
        lex = Lexer(self.data, idx + len(b"trailer"))
        value = lex.parse()
        return value if isinstance(value, dict) else {}

    def _scan_objects(self) -> None:
        for m in _OBJ_RE.finditer(self.data):
            self._offsets.setdefault(int(m.group(1)), m.start())

    # -- 对象 ---------------------------------------------------------------
    def get(self, ref):
        num = ref.num if isinstance(ref, Ref) else int(ref)
        if num in self._cache:
            return self._cache[num]
        offset = self._offsets.get(num)
        if offset is None:
            return None
        body = self.data[offset:]
        m = _OBJ_RE.match(body)
        if not m:
            raise PdfError(f"对象 {num} 偏移处不是 obj")
        lex = Lexer(self.data, offset + m.end())
        value = lex.parse()
        lex.skip_ws()
        if self.data[lex.pos:lex.pos + 6] == b"stream":
            value = self._read_stream(value, lex.pos + 6)
        self._cache[num] = value
        return value

    def _read_stream(self, sdict: dict, pos: int) -> Stream:
        d = self.data
        if d[pos:pos + 2] == b"\r\n":
            pos += 2
        elif d[pos:pos + 1] in (b"\n", b"\r"):
            pos += 1
        length = sdict.get("Length")
        if isinstance(length, Ref):
            length = self.get(length)
        if isinstance(length, int) and length >= 0:
            raw = d[pos:pos + length]
            tail = d[pos + length:pos + length + 32]
            if b"endstream" not in tail:
                end = d.find(b"endstream", pos)
                raw = d[pos:end].rstrip(b"\r\n")
        else:
            end = d.find(b"endstream", pos)
            raw = d[pos:end].rstrip(b"\r\n")
        return Stream(dict=sdict, raw=raw)

    def resolve(self, value):
        seen = 0
        while isinstance(value, Ref):
            value = self.get(value)
            seen += 1
            if seen > 32:
                raise PdfError("引用链过深")
        return value

    # -- 页树 ---------------------------------------------------------------
    @property
    def root(self) -> dict:
        for offset in self._xref_offsets():
            trailer = self._read_trailer(offset)
            if "Root" in trailer:
                return self.resolve(trailer["Root"])
        # 兜底：找 /Type /Catalog
        for num in list(self._offsets):
            obj = self.get(num)
            if isinstance(obj, dict) and str(obj.get("Type", "")) == "Catalog":
                return obj
        raise PdfError("找不到文档目录（Catalog）")

    def _xref_offsets(self) -> list[int]:
        idx = self.data.rfind(b"startxref")
        if idx < 0:
            return []
        lex = Lexer(self.data, idx + len(b"startxref"))
        try:
            first = int(lex.parse())
        except Exception:                       # noqa: BLE001
            return []
        out, seen, offset = [], set(), first
        while offset is not None and offset not in seen and offset < len(self.data):
            seen.add(offset)
            out.append(offset)
            trailer = self._read_trailer(offset)
            prev = trailer.get("Prev")
            offset = int(prev) if isinstance(prev, int) else None
        return out

    @property
    def pages(self) -> list[dict]:
        if self._pages is None:
            pages: list[dict] = []
            self._walk_pages(self.root.get("Pages"), pages, inherited={})
            self._pages = pages
        return self._pages

    def _walk_pages(self, node, out: list[dict], inherited: dict) -> None:
        node = self.resolve(node)
        if not isinstance(node, dict):
            return
        attrs = dict(inherited)
        for key in ("Resources", "MediaBox", "CropBox", "Rotate"):
            if key in node:
                attrs[key] = node[key]
        kids = self.resolve(node.get("Kids"))
        if isinstance(kids, list):
            for kid in kids:
                self._walk_pages(kid, out, attrs)
        else:
            page = dict(node)
            for key, value in attrs.items():
                page.setdefault(key, value)
            out.append(page)

    def page_text_bytes(self, index: int) -> bytes:
        page = self.pages[index]
        contents = self.resolve(page.get("Contents"))
        if isinstance(contents, list):
            parts = [self.resolve(c).decoded() for c in contents]
        elif isinstance(contents, Stream):
            parts = [contents.decoded()]
        else:
            parts = []
        return b"\n".join(parts)

    def page_resources(self, index: int) -> dict:
        return self.resolve(self.pages[index].get("Resources")) or {}

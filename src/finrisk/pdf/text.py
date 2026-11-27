"""内容流解释：把页面绘制指令还原成**带坐标的文字片段**。

只管文字：路径、颜色、图形状态只做栈管理与 CTM 追踪，不渲染。
坐标统一为 PDF 用户空间（原点左下、y 向上）；行聚类与表格定位都基于它。

支持的操作符：q Q cm BT ET Tf Tm Td TD T* TL Tc Tw Tz Ts Tj TJ ' "
遇到不认识的显示类操作符（如 XObject 引用 `Do`）不静默假设，记入 `unknown_ops`，
由上层决定是否视为缺口。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .fonts import FontMap, load_font_map
from .objects import Lexer, Name, PdfDocument, PdfString, Stream, _Keyword

IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def _mul(m1: tuple, m2: tuple) -> tuple:
    """矩阵乘法：先 m1 后 m2（PDF 行向量约定）。"""
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


@dataclass(frozen=True)
class Glyph:
    """单个字符及其基线起点。"""

    text: str
    x: float
    y: float
    size: float
    font: str
    char_code: int = -1

    @property
    def right(self) -> float:
        return self.x + self.size * 0.5


@dataclass(frozen=True)
class Word:
    """同一行内相邻字符组成的词/数字，带左右边界。"""

    text: str
    x0: float
    x1: float
    y: float
    size: float


@dataclass
class Line:
    y: float
    glyphs: list[Glyph] = field(default_factory=list)

    @property
    def x0(self) -> float:
        return min(g.x for g in self.glyphs)

    @property
    def x1(self) -> float:
        last = max(self.glyphs, key=lambda g: g.x)
        return last.x + last.size

    @property
    def size(self) -> float:
        return max(g.size for g in self.glyphs)

    @property
    def text(self) -> str:
        return "".join(g.text for g in self.glyphs)

    def segments(self) -> list[tuple[float, str]]:
        """按横向大间隙切段：返回 [(起点 x, 文本)]。"""
        out: list[tuple[float, str]] = []
        buf: list[str] = []
        start = 0.0
        prev: Glyph | None = None
        for g in self.glyphs:
            if prev is not None and g.x - (prev.x + prev.size * 0.98) > prev.size * 0.6:
                out.append((start, "".join(buf)))
                buf = []
            if not buf:
                start = g.x
            buf.append(g.text)
            prev = g
        if buf:
            out.append((start, "".join(buf)))
        return out

    def words(self) -> list[Word]:
        """按横向间隙切词：间隙 > 0.3 em 视为断开（中文按单字紧排，不会误切）。"""
        out: list[Word] = []
        buf: list[Glyph] = []
        for g in self.glyphs:
            if buf and g.x - (buf[-1].x + buf[-1].size) > buf[-1].size * 0.3:
                out.append(_word(buf))
                buf = []
            buf.append(g)
        if buf:
            out.append(_word(buf))
        return out


@dataclass
class PageText:
    index: int
    width: float
    height: float
    glyphs: list[Glyph] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    unmapped: int = 0
    images: int = 0
    unknown_ops: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    def top(self, y: float) -> float:
        """用户空间 y → 自上而下的行号参考（便于人读）。"""
        return self.height - y


class _TextState:
    __slots__ = ("ctm", "font", "size", "tc", "tw", "th", "tl", "ts")

    def __init__(self) -> None:
        self.ctm = IDENTITY
        self.font = ""
        self.size = 0.0
        self.tc = 0.0
        self.tw = 0.0
        self.th = 1.0
        self.tl = 0.0
        self.ts = 0.0

    def copy(self) -> "_TextState":
        s = _TextState()
        s.ctm = self.ctm
        s.font = self.font
        s.size = self.size
        s.tc = self.tc
        s.tw = self.tw
        s.th = self.th
        s.tl = self.tl
        s.ts = self.ts
        return s


class PageInterpreter:
    def __init__(self, doc: PdfDocument, index: int):
        self.doc = doc
        self.index = index
        self.fonts: dict[str, FontMap] = {}
        self.unknown: list[str] = []

    # -- 字体 ---------------------------------------------------------------
    def font_map(self, name: str) -> FontMap | None:
        if name in self.fonts:
            return self.fonts[name]
        res = self.doc.page_resources(self.index)
        fonts = self.doc.resolve(res.get("Font")) or {}
        ref = fonts.get(name)
        if ref is None:
            return None
        fm = load_font_map(self.doc, ref)
        self.fonts[name] = fm
        return fm

    # -- 解释 ---------------------------------------------------------------
    def run(self) -> PageText:
        page = self.doc.pages[self.index]
        box = self.doc.resolve(page.get("MediaBox")) or [0, 0, 595.3, 841.9]
        width = float(box[2]) - float(box[0])
        height = float(box[3]) - float(box[1])
        out = PageText(index=self.index, width=width, height=height)

        for stream in self._content_streams():
            self._interpret(stream, out)

        out.unmapped = sum(fm.unmapped for fm in self.fonts.values())
        out.unknown_ops = sorted(set(self.unknown))
        out.lines = _group_lines(out.glyphs)
        return out

    def _content_streams(self) -> list[bytes]:
        page = self.doc.pages[self.index]
        contents = self.doc.resolve(page.get("Contents"))
        if isinstance(contents, list):
            parts = [self.doc.resolve(c) for c in contents]
        elif isinstance(contents, Stream):
            parts = [contents]
        else:
            parts = []
        return [p.decoded() for p in parts if isinstance(p, Stream)]

    def _interpret(self, data: bytes, out: PageText) -> None:
        state = _TextState()
        stack: list[_TextState] = []
        tm = IDENTITY
        tlm = IDENTITY
        operands: list = []

        lex = Lexer(data)
        while True:
            lex.skip_ws()
            if lex.pos >= len(lex.data):
                break
            obj = lex.parse()
            if isinstance(obj, _Keyword):
                op = obj.value
                if op == "BI":
                    # 内联图像：跳到 EI
                    end = lex.data.find(b"EI", lex.pos)
                    lex.pos = len(lex.data) if end < 0 else end + 2
                    operands.clear()
                    continue
                if op == "q":
                    stack.append(state.copy())
                elif op == "Q":
                    if stack:
                        state = stack.pop()
                elif op == "cm" and len(operands) == 6:
                    state.ctm = _mul(tuple(float(v) for v in operands), state.ctm)
                elif op == "BT":
                    tm = tlm = IDENTITY
                elif op == "Tf" and len(operands) == 2:
                    state.font = str(operands[0])
                    state.size = float(operands[1])
                elif op == "Tm" and len(operands) == 6:
                    tm = tlm = tuple(float(v) for v in operands)
                elif op == "Td" and len(operands) == 2:
                    tlm = _mul((1.0, 0.0, 0.0, 1.0, float(operands[0]), float(operands[1])), tlm)
                    tm = tlm
                elif op == "TD" and len(operands) == 2:
                    state.tl = -float(operands[1])
                    tlm = _mul((1.0, 0.0, 0.0, 1.0, float(operands[0]), float(operands[1])), tlm)
                    tm = tlm
                elif op == "T*":
                    tlm = _mul((1.0, 0.0, 0.0, 1.0, 0.0, -state.tl), tlm)
                    tm = tlm
                elif op == "TL" and len(operands) == 1:
                    state.tl = float(operands[0])
                elif op == "Tc" and len(operands) == 1:
                    state.tc = float(operands[0])
                elif op == "Tw" and len(operands) == 1:
                    state.tw = float(operands[0])
                elif op == "Tz" and len(operands) == 1:
                    state.th = float(operands[0]) / 100.0
                elif op == "Ts" and len(operands) == 1:
                    state.ts = float(operands[0])
                elif op == "Tj" and len(operands) == 1:
                    tm = self._show(state, operands[0], out, tm)
                elif op == "TJ" and len(operands) == 1:
                    items = operands[0] if isinstance(operands[0], list) else []
                    for item in items:
                        if isinstance(item, PdfString):
                            tm = self._show(state, item, out, tm)
                        elif isinstance(item, (int, float)):
                            shift = -float(item) / 1000.0 * state.size * state.th
                            tm = _mul((1.0, 0.0, 0.0, 1.0, shift, 0.0), tm)
                elif op == "'" and len(operands) == 1:
                    tlm = _mul((1.0, 0.0, 0.0, 1.0, 0.0, -state.tl), tlm)
                    tm = tlm
                    tm = self._show(state, operands[0], out, tm)
                elif op == '"' and len(operands) == 3:
                    state.tw = float(operands[0])
                    state.tc = float(operands[1])
                    tlm = _mul((1.0, 0.0, 0.0, 1.0, 0.0, -state.tl), tlm)
                    tm = tlm
                    tm = self._show(state, operands[2], out, tm)
                elif op in ("BDC", "BMC", "DP"):
                    pass
                elif op == "Do" and len(operands) == 1:
                    self._do(operands[0], out)
                operands.clear()
            else:
                operands.append(obj)

    def _do(self, name, out: PageText) -> None:
        """XObject：图片跳过并计数；Form 里的文字本版不展开，**显式记录**而非静默丢。"""
        res = self.doc.page_resources(self.index)
        xobjects = self.doc.resolve(res.get("XObject")) or {}
        obj = self.doc.resolve(xobjects.get(str(name)))
        subtype = str(obj.dict.get("Subtype", "")) if isinstance(obj, Stream) else ""
        if subtype == "Image":
            out.images += 1
            return
        self.unknown.append(f"Do:{subtype or 'unknown'}")

    def _show(self, state: _TextState, operand, out: PageText, tm: tuple) -> tuple:
        if not isinstance(operand, PdfString):
            return tm
        fm = self.font_map(state.font)
        if fm is None:
            out.glyphs.append(Glyph("\ufffd", 0.0, 0.0, 0.0, state.font, -1))
            return tm
        raw = operand.raw
        codes = _codes(raw, fm)
        for code in codes:
            ch = fm._char(code)
            trm = _mul(tm, state.ctm)
            size = abs(state.size) * math.sqrt(abs(trm[0] * trm[3] - trm[1] * trm[2]))
            out.glyphs.append(Glyph(ch, trm[4], trm[5], size, state.font, code))
            w = fm.widths.get(code, fm.default_width) / 1000.0
            advance = (w * state.size + state.tc + (state.tw if code == 32 else 0.0)) * state.th
            tm = _mul((1.0, 0.0, 0.0, 1.0, advance, 0.0), tm)
        return tm


def _codes(raw: bytes, fm: FontMap) -> list[int]:
    if fm.two_byte:
        return [(raw[i] << 8) | raw[i + 1] for i in range(0, len(raw) - 1, 2)]
    return list(raw)


def _word(glyphs: list[Glyph]) -> Word:
    last = glyphs[-1]
    return Word(
        text="".join(g.text for g in glyphs),
        x0=glyphs[0].x,
        x1=last.x + last.size,
        y=glyphs[0].y,
        size=max(g.size for g in glyphs),
    )


def _group_lines(glyphs: list[Glyph]) -> list[Line]:
    visible = [g for g in glyphs if g.text.strip() and g.size > 0]
    if not visible:
        return []
    sizes = sorted(g.size for g in visible)
    median = sizes[len(sizes) // 2]
    tol = max(median * 0.45, 0.8)
    ordered = sorted(visible, key=lambda g: (-g.y, g.x))
    lines: list[Line] = []
    for g in ordered:
        if lines and abs(lines[-1].y - g.y) <= tol:
            lines[-1].glyphs.append(g)
        else:
            lines.append(Line(y=g.y, glyphs=[g]))
    for line in lines:
        line.glyphs.sort(key=lambda g: g.x)
    lines.sort(key=lambda ln: -ln.y)
    return lines


def extract_page(doc: PdfDocument, index: int) -> PageText:
    return PageInterpreter(doc, index).run()

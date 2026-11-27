"""有据回答：把检索到的候选片段装成一句一句都能翻回原文的答复。

为什么不能"检索完直接喂给模型写一段"
--------------------------------
那会得到本项目最想避免的东西：**读起来很像结论、但每个数字都来路不明**。
检索结果里明明写着"142,343（百万元）"，模型顺手写成"1423.43 亿元"——两个数
都对，可中间那一步换算是模型做的，没人核过，事后也翻不回去。

所以这一层把"写"与"算"分开：

- **作答只搬原文**。确定性作答器不生成任何新数字，只把片段里的原话摘出来，
  每条后面跟一个引用号。数字是原文的，单位是原文的，页码/链接也是原文的。
- **模型可以润色，但过不了审计就不采用**。`compose(..., writer=...)` 允许
  接一个写手（模型）。写手写完，`audit()` 逐个数字比对：**只要有一个数字不在
  被引用的片段里、也不在用户自己的问题里，整段作废**，回落到确定性作答，
  并把违规项原样记进 `violations`。这不是"提高质量"，这是**不许编数**。

三条边界（对外只能这么讲）
--------------------------
1. 片段是 `candidate`，`semantic_support=unreviewed`。有引用 ≠ 已核实。
2. 不做单位换算。原文写百万元、你问亿元，答案只会告诉你"原文单位是百万元"，
   换算请您自己来或走主流程的受控计算。
3. 查不到就说查不到，并说清是哪条通道没跑到 / 没命中，**不用"可能""一般来说"
   把空洞补成一句话**。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping, Sequence

CONTRACT = "grounded-answer-v1"

#: 固定边界说明。措辞属于产品承诺，不接受调用方覆盖。
BOUNDARY = ("以上每一句都来自检索片段原文，引用编号可回查；片段本身仍是候选，"
            "语义支持未复核，不构成结论。本答复不做单位换算、不补全未检索到的内容。")

#: 作答状态：
#: - `answered`：问题里的每个数字都能在片段里找到，且没有缺口；
#: - `partial`：答了一部分，缺口逐条列出（最常见）；
#: - `refused`：一条片段都没有，明确说查不到；
#: - `blocked`：写手输出没过数字审计，已作废并回落到确定性作答。
STATUSES: tuple[str, ...] = ("answered", "partial", "refused", "blocked")

#: 单位表只用于**标注原文单位**，不用于换算。
UNITS: tuple[str, ...] = ("万亿元", "亿元", "百万元", "千元", "万元", "元")

_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])(\d[\d,]*(?:\.\d+)?)(\s*%|％)?")
_CN_RUN = re.compile(r"[零一二两三四五六七八九十百千万亿]{2,}")
_CIT_REF = re.compile(r"\[C(\d{1,2})\]")

_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_SMALL = {"十": 10, "百": 100, "千": 1000}
_CN_SECTION = {"万": 10 ** 4, "亿": 10 ** 8}


# --------------------------------------------------------------------------- #
# 数字：中英文两套都要认，否则"七万三千三百一十"会漏判
# --------------------------------------------------------------------------- #
def cn_to_int(text: str) -> int | None:
    """把「七万三千三百一十」这类中文数字转成整数；结构不合规返回 None。

    只处理本项目实际会遇到的形态（整数、万/亿分节）。**不猜**：出现连续
    单位（三千百）或空段一律返回 None，由调用方当作"未识别"。
    """
    if not text:
        return None
    total = 0
    section = 0
    number = 0
    seen_any = False
    for char in text:
        if char in _CN_DIGIT:
            number = _CN_DIGIT[char]
            seen_any = True
        elif char in _CN_SMALL:
            if number == 0:
                number = 1                      # 「十三」= 13
            section += number * _CN_SMALL[char]
            number = 0
            seen_any = True
        elif char in _CN_SECTION:
            section += number
            if section == 0:
                section = 1                     # 「万」单用
            total += section * _CN_SECTION[char]
            section = 0
            number = 0
            seen_any = True
        else:
            return None
    if not seen_any:
        return None
    return total + section + number


#: 这些「中文数字串」其实是单位词，不是数：把「百万」当 1000000 会造成
#: 假阳性——模型写"142,343 百万元"，审计会凭空多出一个 1,000,000。
_UNIT_WORDS = frozenset({"百", "千", "万", "亿", "十", "百万", "千万", "万亿",
                         "百亿", "千亿", "十万", "百万亿", "万亿元"})


def _cn_value(run: str) -> int | None:
    """只把**像数字的**中文串换算；单位词一律不认。"""
    if run in _UNIT_WORDS:
        return None
    if not any(char in _CN_DIGIT for char in run) and "十" not in run:
        return None
    return cn_to_int(run)


def numbers_in(text: str) -> list[tuple[str, float]]:
    """抽出文本里所有数字：`[(原样, 数值)]`。中文数字也换算成数值。"""
    out: list[tuple[str, float]] = []
    for match in _NUMBER.finditer(text or ""):
        raw = match.group(1).replace(",", "")
        try:
            out.append((match.group(0).strip(), float(raw)))
        except ValueError:
            continue
    for match in _CN_RUN.finditer(text or ""):
        value = _cn_value(match.group(0))
        if value is not None:
            out.append((match.group(0), float(value)))
    return out


def _same(a: float, b: float) -> bool:
    if a == b:
        return True
    scale = max(abs(a), abs(b), 1.0)
    return abs(a - b) <= 1e-9 * scale


# --------------------------------------------------------------------------- #
# 引用与结论
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class Citation:
    cid: str
    source: str                 # local / web
    label: str
    title: str
    locator: str                # 「第 28 页」/ URL
    snippet: str
    evidence_status: str = "candidate"
    semantic_support: str = "unreviewed"

    def as_dict(self) -> dict:
        return {"cid": self.cid, "source": self.source, "label": self.label,
                "title": self.title, "locator": self.locator,
                "snippet": self.snippet, "evidence_status": self.evidence_status,
                "semantic_support": self.semantic_support}

    def one_line(self) -> str:
        where = f" · {self.locator}" if self.locator else ""
        return f"[{self.cid}] {self.label}{where} · {self.title}"


@dataclass(frozen=True, slots=True)
class Claim:
    text: str
    citations: tuple[str, ...]

    def as_dict(self) -> dict:
        return {"text": self.text, "citations": list(self.citations)}


@dataclass
class GroundedAnswer:
    question: str
    status: str
    claims: list[Claim]
    gaps: list[str]
    citations: list[Citation]
    audit: dict
    writer: str = "deterministic"
    boundary: str = BOUNDARY
    note: str = "片段为候选，语义支持未复核；本答复不构成结论"
    #: 表格里列间无分隔符的行：**照录原文、标注未拆**，不进 `claims`，
    #: 因此不参与"数字必须可追溯"的审计通道——它们是给人自己核对的原始行。
    verbatim: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"contract": CONTRACT, "question": self.question,
                "status": self.status, "writer": self.writer,
                "claims": [c.as_dict() for c in self.claims],
                "gaps": list(self.gaps),
                "citations": [c.as_dict() for c in self.citations],
                "verbatim": [dict(v) for v in self.verbatim],
                "audit": dict(self.audit), "boundary": self.boundary,
                "note": self.note, "evidence_status": "candidate",
                "semantic_support": "unreviewed", "human_reviewed": False,
                "publish_eligible": False}

    def as_text(self) -> str:
        """纯文本版：页面与控制台共用同一份措辞，避免两处说法不一致。"""
        lines: list[str] = []
        for claim in self.claims:
            refs = "".join(f"[{c}]" for c in claim.citations)
            lines.append(f"{claim.text}{refs}")
        if self.verbatim:
            lines.append("")
            lines.append("原文照录（表格列间无分隔符，未拆列）：")
            lines.extend(f"- [{v['cid']}] {v['line']}" for v in self.verbatim)
        if self.gaps:
            lines.append("")
            lines.append("未能回答的部分：")
            lines.extend(f"- {gap}" for gap in self.gaps)
        if self.citations:
            lines.append("")
            lines.append("引用：")
            lines.extend(c.one_line() for c in self.citations)
        lines.append("")
        lines.append(self.boundary)
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 从命中造引用
# --------------------------------------------------------------------------- #
def _locator(hit: Mapping[str, object]) -> str:
    page = hit.get("page")
    if isinstance(page, int):
        return f"第 {page} 页"
    url = str(hit.get("url") or "")
    return url


def _title(hit: Mapping[str, object]) -> str:
    for key in ("document_title", "title"):
        value = hit.get(key)
        if value:
            return str(value)
    return "未标标题的片段"


def build_citations(sources: Iterable, *, limit: int = 3, per_source: int = 2) -> list[Citation]:
    """按通道顺序造引用。每个通道最多 `per_source` 条，总数不超过 `limit`。"""
    citations: list[Citation] = []
    for source in sources:
        taken = 0
        for hit in getattr(source, "hits", ()) or ():
            if len(citations) >= limit:
                return citations
            if taken >= per_source:
                break
            snippet = str(hit.get("snippet") or "").strip()
            if not snippet:
                continue
            citations.append(Citation(
                cid=f"C{len(citations) + 1}", source=str(source.name),
                label=str(source.label), title=_title(hit),
                locator=_locator(hit), snippet=snippet,
                evidence_status=str(hit.get("evidence_status") or "candidate"),
                semantic_support=str(hit.get("semantic_support") or "unreviewed")))
            taken += 1
    return citations


def _overlap_tokens(question: str, text: str, *, limit: int = 3) -> list[str]:
    """问题里**确实出现在片段中**的片段（长的优先）。

    用途只有一个：决定摘录窗口从哪里开始。表格类片段开头往往是"单位：百万元"
    这种表头，关键数字在后面几十个字；从头截会把最该看的那一行截掉。
    """
    found: list[str] = []
    for size in range(8, 1, -1):
        for start in range(0, max(0, len(question) - size) + 1):
            token = question[start:start + size]
            if token.strip() and token in text and token not in found:
                found.append(token)
        if len(found) >= limit:
            break
    # 去掉被更长片段包含的短片段，按出现位置排序
    kept: list[str] = [t for t in found if not any(t != o and t in o for o in found)]
    kept = kept[:limit]
    return sorted(kept, key=lambda t: text.find(t))


def _is_glued(surface: str) -> bool:
    """判断一个数字串是不是「多列粘连」：`142,343133,3686.73` 这种。

    判据很窄：带千分位、且除了第一组之外有一组的长度不是 3 —— 正常数字不会这样。
    窄是刻意的：判宽了会把正常数字误标成不可用。
    """
    body = surface.split("%")[0].split("％")[0]
    if "," not in body:
        return False
    groups = body.split(".")[0].split(",")
    if len(groups) < 2:
        return False
    return any(len(group) != 3 for group in groups[1:])


def _glued_in(text: str) -> list[str]:
    return [surface for surface, _ in numbers_in(text) if _is_glued(surface)]


def _redact_glued(text: str) -> tuple[str, int]:
    """把粘连数字换成显式占位，并返回替换次数。

    为什么不照抄：`142,343133,3686.73` 抄到页面上，读者会把它当成一个数。
    拆列需要列边界信息，而片段里没有——**没有的信息不能靠猜补**。
    """
    count = 0
    out = text
    for surface, _ in numbers_in(text):
        if _is_glued(surface) and surface in out:
            out = out.replace(surface, "〔表格多列数字粘连，已略〕")
            count += 1
    return out, count


def _flatten(text: str) -> str:
    """把片段压成一行，但**保留列分隔**。

    表格里的 `142,343  133,368  6.73` 如果直接折叠空白，就会变成
    `142,343133,3686.73`——一串看着像数字、实际是三个数粘在一起的东西。
    所以换行处插入 ` / `，让人一眼看出这是三列。
    """
    line_broken = re.sub(r"[ \t]*\n[ \t\n]*", " / ", text or "")
    return re.sub(r"[ \t]{2,}", " ", line_broken).strip(" /")


def _excerpt(snippet: str, limit: int = 120, focus: Sequence[str] = ()) -> str:
    """截取片段预览。**不许把数字切成两半**，也不许把关键行丢掉。

    截断点落在数字中间时（原文 `142,343` 被切成 `14`），页面上就会出现一个
    真实存在但不属于原文的数字——这比"没给数"糟得多：它看起来像原文说的。
    所以一旦发现截断点两侧都是数字字符，就退到这个数字之前再收尾。
    """
    text = _flatten(snippet)
    if len(text) <= limit:
        return text
    start = 0
    for token in focus:
        pos = text.find(token)
        if pos > 24:
            start = pos - 24
            break
    cut = text[start:start + limit]
    at_end = start + limit < len(text)
    if at_end:
        tail_char = cut[-1:] or ""
        next_char = text[start + limit:start + limit + 1]
        if re.match(r"[\d,.]", tail_char) and re.match(r"[\d,.]", next_char):
            cut = re.sub(r"[\d,.]*$", "", cut)
        elif re.search(r"\d$", cut) and re.match(r"\d", next_char):
            cut = re.sub(r"\d*$", "", cut)
    prefix = "…" if start > 0 else ""
    suffix = "…（片段已截断，完整内容见引用）" if at_end else ""
    return prefix + cut.rstrip(" ,.") + suffix


def _units_in(snippet: str) -> list[str]:
    return [unit for unit in UNITS if unit in snippet]


# --------------------------------------------------------------------------- #
# 审计：数字必须能翻回被引用的片段
# --------------------------------------------------------------------------- #
def _digits_only(surface: str) -> str:
    return re.sub(r"[^\d.]", "", surface)


def audit(text: str, citations: Sequence[Citation], *,
          question: str = "", extra_allowed: Iterable[float] = ()) -> dict:
    """逐数字审计。返回 `{"ok", "checked", "unbacked", "unverifiable_split", ...}`。

    `unbacked` 非空即视为**不允许发布**：宁可退回确定性作答，也不让一个
    "读起来对、来源不明"的数字出现在页面上。
    `ambiguous`（多列粘连）、`unverifiable_split`（数字只以粘连形式出现）
    同样不允许发布：它们虽然来自原文，但**读不成一个能验证的数**。

    为什么要单列 `unverifiable_split`：模型看到 `营业收入142,343133,3686.73`，
    写成"142,343 百万元"——这个拆法很可能对，但**验证不了**是哪一列。
    若笼统报成"找不到出处"，会让人以为模型编数，其实是我们无法确认。两种
    情况必须分开说，否则反证与复盘都会跑偏。
    """
    allowed: list[float] = [value for _, value in numbers_in(question)]
    allowed.extend(float(v) for v in extra_allowed)
    glued_digits: list[str] = []
    for citation in citations:
        allowed.extend(value for _, value in numbers_in(citation.snippet))
        glued_digits.extend(_digits_only(s) for s in _glued_in(citation.snippet))

    unbacked: list[dict] = []
    unverifiable: list[dict] = []
    checked = 0
    for surface, value in numbers_in(text):
        checked += 1
        if any(_same(value, item) for item in allowed):
            continue
        digits = _digits_only(surface)
        if digits and any(digits in run for run in glued_digits):
            unverifiable.append({"surface": surface})
        else:
            unbacked.append({"surface": surface, "value": value})
    ambiguous = _glued_in(text)
    unparsed = [run for run in _CN_RUN.findall(text or "") if cn_to_int(run) is None]
    return {"ok": not unbacked and not ambiguous and not unverifiable,
            "checked": checked, "unbacked": unbacked,
            "unverifiable_split": unverifiable, "ambiguous": ambiguous,
            "chinese_unparsed": unparsed}


def _check_question_numbers(question: str, citations: Sequence[Citation]) -> list[str]:
    """问题里给了数字、但片段里一个都没有 → 必须说"无法据此判断"。

    这一步是产品边界的核心：用户拿 1423.43 亿来问"对不对"，而原文是
    142,343 百万元。代码**不替**他换算——换算就是替用户做了没被核过的一步。
    """
    given = numbers_in(question)
    if not given or not citations:
        return []
    haystack = [value for c in citations for _, value in numbers_in(c.snippet)]
    missing = [surface for surface, value in given
               if not any(_same(value, item) for item in haystack)]
    if not missing:
        return []
    units = sorted({unit for c in citations for unit in _units_in(c.snippet)})
    unit_text = "、".join(units) if units else "（片段里没有可识别的单位）"
    return [f"问题中的数字 {'、'.join(missing)} 未出现在任何检索片段中；"
            f"片段里的原文单位是 {unit_text}。系统不做单位换算，"
            "因此无法据此判断这个数对不对。"]


# --------------------------------------------------------------------------- #
# 作答
# --------------------------------------------------------------------------- #
def _deterministic(question: str, citations: Sequence[Citation]
                   ) -> tuple[list[Claim], int]:
    """只搬原文：一条引用一句，句子由固定模板 + 片段原文组成。

    返回 `(claims, 粘连处数)`：粘连数字被换成占位词，数量由上层写进缺口说明。
    """
    claims: list[Claim] = []
    glued_total = 0
    for citation in citations:
        units = _units_in(citation.snippet)
        unit_part = f"（原文单位：{'、'.join(units)}）" if units else ""
        focus = _overlap_tokens(question, citation.snippet)
        excerpt, glued = _redact_glued(_excerpt(citation.snippet, focus=focus))
        glued_total += glued
        claims.append(Claim(
            text=f"根据{citation.label}的这段原文{unit_part}：{excerpt}",
            citations=(citation.cid,)))
    return claims, glued_total


def _writer_lines(text: str, citations: Sequence[Citation]) -> list[Claim]:
    """把写手的自由文本切句，并按句内的 `[Cn]` 标注归属。"""
    valid = {c.cid for c in citations}
    claims: list[Claim] = []
    for raw in re.split(r"[\n。；]+", text or ""):
        line = raw.strip()
        if not line:
            continue
        refs = tuple(dict.fromkeys(f"C{m.group(1)}" for m in _CIT_REF.finditer(line)
                                   if f"C{m.group(1)}" in valid))
        claims.append(Claim(text=line, citations=refs))
    return claims


def _verbatim_rows(citations: Sequence[Citation], question: str = "",
                   limit: int = 4) -> list[dict]:
    """挑出含粘连数字的原始行，照录给人自己核对（标注"未拆"）。

    与问题关键词相关的行排在前面：一张利润表有十几行粘连，先给用户看他要的
    那一行，比按行号顺序列出来有用。
    """
    rows: list[dict] = []
    for citation in citations:
        focus = _overlap_tokens(question, citation.snippet)
        lines = [line.strip() for line in re.split(r"\s*/\s*", _flatten(citation.snippet))]
        glued = [line for line in lines if _glued_in(line)]
        glued.sort(key=lambda line: 0 if any(token in line for token in focus) else 1)
        for line in glued:
            rows.append({"cid": citation.cid, "line": line[:160], "split": False})
            if len(rows) >= limit:
                return rows
    return rows


def _check_entity(entity: str, citations: Sequence[Citation]
                  ) -> tuple[list[Citation], list[str]]:
    """主体绑定：片段里没出现这个主体，就不能拿它当这个主体的数据。

    这是检索最典型的静默失败：库里只有 A 公司的报告，问 B 公司，词法检索
    仍然会返回 A 的片段——分数还挺高。若不拦，页面会给出"B 公司营业收入
    …"而正文其实是 A 的。**宁可拒绝，也不张冠李戴。**
    """
    name = (entity or "").strip()
    if not name:
        return list(citations), []
    keep = [c for c in citations if name in (c.title + c.snippet)]
    dropped = [c for c in citations if c not in keep]
    if not dropped:
        return keep, []
    if not keep:
        titles = "、".join(dict.fromkeys(c.title for c in dropped))[:120]
        return [], [f"检索片段里没有出现「{name}」：命中的是别的主体（{titles}），"
                    "不能当作它的数据引用。请确认主体名称，或先导入该主体的文档。"]
    return keep, [f"{len(dropped)} 条片段没有出现「{name}」，已剔除，未作引用。"]


def compose(question: str, bundle, *, limit: int = 3, per_source: int = 2,
            writer: Callable[[Mapping[str, object]], str] | None = None,
            expect_entity: str = "") -> GroundedAnswer:
    """把一次取证的候选片段装成答复。

    `writer` 传了就先用它写、再审计；不传就只搬原文。**两条路都不放过审计**。
    `expect_entity` 是这一轮已经确定的主体；给了就要求片段里出现它。
    """
    text = str(question or "").strip()
    if not text:
        raise ValueError("问题不能为空")
    if len(text) > 500:
        raise ValueError(f"问题超长（{len(text)} > 500）")
    if limit < 1 or per_source < 1:
        raise ValueError("limit 与 per_source 必须为正整数")

    citations = build_citations(getattr(bundle, "sources", ()) or (),
                                limit=limit, per_source=per_source)
    citations, entity_gaps = _check_entity(expect_entity, citations)
    if not citations and entity_gaps:
        return GroundedAnswer(
            question=text, status="refused", claims=[], gaps=entity_gaps,
            citations=[], audit={"ok": True, "checked": 0, "unbacked": [],
                                 "unverifiable_split": [], "ambiguous": [],
                                 "chinese_unparsed": [],
                                 "skipped": "主体不匹配，未引用任何片段"},
            note="片段与主体不符，未生成结论")
    raw_citations = [{"cid": c.cid, "label": c.label, "locator": c.locator,
                      "title": c.title, "snippet": c.snippet} for c in citations]

    if not citations:
        reason = _no_hit_reason(bundle)
        return GroundedAnswer(
            question=text, status="refused", claims=[],
            gaps=[reason, "没有可用片段时不作推测；请换检索词，或先导入对应文档。"],
            citations=[], audit={"ok": True, "checked": 0, "unbacked": [],
                                 "chinese_unparsed": [], "skipped": "没有片段可审计"},
            note="未检索到任何片段，因此没有生成任何结论")

    claims, glued_total = _deterministic(text, citations)
    used_writer = "deterministic"
    # 确定性作答也要过审计：摘录本应逐字来自片段，一旦不过就是本模块自己出错，
    # 必须当场暴露（而不是"因为是我生成的所以一定对"）。
    audit_result: dict = {**audit(" ".join(c.text for c in claims), citations,
                                  question=text), "scope": "deterministic"}
    status = "partial" if audit_result["ok"] else "blocked"
    if not audit_result["ok"]:
        gaps_early = ["确定性作答的数字审计未通过，本答复已作废，请勿引用。"]
    else:
        gaps_early = []

    # 确定性作答审计不过，说明本模块自己出了问题：不许再让写手往下写。
    if writer is not None and audit_result["ok"]:
        allowed = sorted({value for c in citations for _, value in numbers_in(c.snippet)})
        produced = writer({"question": text, "citations": raw_citations,
                           "allowed_numbers": allowed, "boundary": BOUNDARY,
                           # 粘连的原始行也交给写手看：不告诉它，它会以为这些数字
                           # 可以照抄；告诉它"这三列没分隔"，它才有机会不擅自拆。
                           "verbatim": _verbatim_rows(citations, text)})
        produced_text = str(produced or "").strip()
        if produced_text:
            result = audit(produced_text, citations, question=text)
            result["scope"] = "writer"
            audit_result = result
            if result["ok"]:
                claims = _writer_lines(produced_text, citations) or claims
                used_writer = "writer"
            else:
                # 审计不过 → 整段作废，保留确定性作答；违规项照原样留下。
                status = "blocked"
                used_writer = "writer_rejected"
                audit_result = {**result, "rejected_text": produced_text[:800]}

    gaps = list(entity_gaps) + list(gaps_early) + _check_question_numbers(text, citations)
    if glued_total:
        gaps.append(f"片段中有 {glued_total} 处表格列间没有分隔符，数字连在一起读不成一个数；"
                    "这些位置已用占位词标出，未作引用。拆列需要原文版式，本系统不猜。")
    covered = {cid for claim in claims for cid in claim.citations}
    for citation in citations:
        if citation.cid not in covered:
            gaps.append(f"片段 {citation.cid} 未被任何一句引用，仅列在引用清单里备查。")

    if not gaps and status != "blocked":
        status = "answered"
    return GroundedAnswer(question=text, status=status, claims=claims, gaps=gaps,
                          citations=citations, audit=audit_result, writer=used_writer,
                          verbatim=_verbatim_rows(citations, text))


def _no_hit_reason(bundle) -> str:
    sources = list(getattr(bundle, "sources", ()) or ())
    if not sources:
        return "这次没有选择任何检索通道。"
    parts: list[str] = []
    for source in sources:
        label = getattr(source, "label", getattr(source, "name", "通道"))
        status = str(getattr(source, "status", "unknown"))
        reason = str(getattr(source, "reason", "") or "")
        if status == "ok":
            parts.append(f"{label}：返回了结果但没有可用片段")
        elif status == "empty":
            parts.append(f"{label}：没有命中")
        elif status in ("contract_only", "unavailable"):
            parts.append(f"{label}：通道没跑起来（{reason or status}）")
        else:
            parts.append(f"{label}：{status}" + (f"（{reason}）" if reason else ""))
    return "；".join(parts) + "。"


# --------------------------------------------------------------------------- #
# 接到多轮对话：这一轮到底该拿什么去检索
# --------------------------------------------------------------------------- #
def question_from_turn(turn: Mapping[str, object]) -> str:
    """把一轮的**生效槽**还原成检索问句。

    为什么不用原话：原话往往是"同比增长多少"这种省略句，直接拿去检索会命中
    一堆无关片段。生效槽是代码裁定过的（继承/覆盖都算过），拿它组问句，
    多轮才接得上。
    """
    effective = turn.get("effective") if isinstance(turn, Mapping) else None
    if isinstance(effective, Mapping):
        metrics = effective.get("metrics") or ()
        if isinstance(metrics, str):
            metrics = (metrics,)
        parts = [str(effective.get("entity") or "").strip(),
                 str(effective.get("period") or "").strip(),
                 *(str(m).strip() for m in metrics)]
        query = " ".join(p for p in parts if p)
        if query:
            return query
    return str((turn or {}).get("utterance") or "").strip() if isinstance(turn, Mapping) else ""


def answer_turn(turn: Mapping[str, object], registry, *, include_web: bool = False,
                limit: int = 4, writer: Callable[[Mapping[str, object]], str] | None = None
                ) -> GroundedAnswer:
    """按会话里这一轮的状态作答。

    澄清轮**不作答**：拿一个还没确定的语境去检索，只会检索到别的东西，
    然后一本正经地回答另一个问题。
    """
    action = str((turn or {}).get("action") or "")
    if action in ("clarify", "empty_input"):
        question = str(turn.get("clarification", {}).get("question")
                       or "请先补齐必要信息") if isinstance(turn, Mapping) else "请先补齐必要信息"
        return GroundedAnswer(
            question=question, status="refused", claims=[],
            gaps=["这一轮是澄清轮：上下文还不够明确，未发起检索，也没有给结论。"],
            citations=[], audit={"ok": True, "checked": 0, "unbacked": [],
                                 "unverifiable_split": [], "ambiguous": [],
                                 "chinese_unparsed": [],
                                 "skipped": "澄清轮不审计"},
            note="澄清轮：只提问，不作答")

    query = question_from_turn(turn)
    if not query:
        return GroundedAnswer(
            question="", status="refused", claims=[],
            gaps=["这一轮没有任何可用的主体/指标，无法检索；请说明要看什么。"],
            citations=[], audit={"ok": True, "checked": 0, "unbacked": [],
                                 "unverifiable_split": [], "ambiguous": [],
                                 "chinese_unparsed": [],
                                 "skipped": "没有检索词"},
            note="没有检索词，未作答")
    from .evidence import gather
    bundle = gather(registry, query, limit=limit, include_web=include_web)
    effective = turn.get("effective") if isinstance(turn, Mapping) else None
    entity = str((effective or {}).get("entity") or "") if isinstance(effective, Mapping) else ""
    return compose(query, bundle, limit=limit, writer=writer, expect_entity=entity)

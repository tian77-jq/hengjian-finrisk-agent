"""交付物：把一次已核对的结果装订成文件——**先看能不能交，再决定写不写**。

这个模块的全部意义在于「拒绝」
--------------------------
交付是整条链上唯一会产出"可以拿出去的东西"的动作。所以它不是排版工具，
是一道闸门：

1. **没有签署就不写**。`signoff` 必须含真实署名、时间与明确决定，
   且决定只能是 `approve`。空字符串、`TODO`、`待填`、`test` 一律视为没签。
2. **结论被拦下的不写**。`verdict=blocked` 的材料装订成 PDF 也还是被拦下的
   材料，生成文件只会让它看起来可以流通。
3. **草稿与正式分开**。这是本项目最容易含糊的一处：库里有草稿，就有人说
   "已交付"。所以 `kind="formal"` 额外要求 `human_reviewed is True`——
   真人逐条复核 0 条时，正式交付**生成不出来**，这不是 bug，是结论。
4. **草稿必须自带水印**。文件第一段就写明"未经人工逐条复核，不得作为正式
   结论使用"，让它在离开系统之后仍然带着这个约束。

写文件用独占创建（`x` 模式）：同名已存在就报错，不覆盖——覆盖会让"上一版
到底长什么样"永久丢失。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

CONTRACT = "deliverable-v1"

KINDS: tuple[str, ...] = ("draft", "formal")

#: 出现在署名里就说明"还没人真的签"。
PLACEHOLDER = ("todo", "tbd", "待填", "待定", "test", "xxx", "测试", "示例")

DRAFT_WATERMARK = ("本文件为草稿：未经人工逐条复核，不得对外作为正式结论使用。"
                   "文中数值与结论仍以系统内记录为准。")

_SLUG = re.compile(r"[^0-9a-zA-Z_-]+")


class DeliveryRefused(ValueError):
    """不满足交付条件。`reasons` 逐条给，不允许合并成"交付失败"。"""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("；".join(reasons))
        self.reasons = tuple(reasons)


@dataclass(frozen=True, slots=True)
class Signoff:
    reviewer: str
    decision: str
    signed_at: str
    note: str = ""

    def as_dict(self) -> dict:
        return {"reviewer": self.reviewer, "decision": self.decision,
                "signed_at": self.signed_at, "note": self.note}


def parse_signoff(raw: Mapping[str, object] | None) -> Signoff:
    """校验署名。**缺一项就拒**，不做默认值补全。"""
    if not isinstance(raw, Mapping):
        raise DeliveryRefused(["缺少 signoff：交付必须有人签字，系统不代签"])
    reasons: list[str] = []
    reviewer = str(raw.get("reviewer") or "").strip()
    decision = str(raw.get("decision") or "").strip().lower()
    signed_at = str(raw.get("signed_at") or "").strip()
    if not reviewer:
        reasons.append("signoff.reviewer 为空：必须写清是谁确认的")
    if any(word in reviewer.lower() for word in PLACEHOLDER):
        reasons.append(f"signoff.reviewer「{reviewer}」是占位词，不算签署")
    if decision != "approve":
        reasons.append(f"signoff.decision 必须是 approve，当前是「{decision or '空'}」")
    if not signed_at:
        reasons.append("signoff.signed_at 为空：签署时间不能由系统代填")
    elif not re.match(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2})?)?", signed_at):
        reasons.append(f"signoff.signed_at「{signed_at}」不是可读时间（需 ISO 8601）")
    if reasons:
        raise DeliveryRefused(reasons)
    return Signoff(reviewer=reviewer, decision=decision, signed_at=signed_at,
                   note=str(raw.get("note") or ""))


def _verdict_of(review: Mapping[str, object]) -> str:
    for key in ("verdict", "headline", "status"):
        value = review.get(key)
        if value:
            return str(value)
    return ""


def check(review: Mapping[str, object], signoff: Mapping[str, object] | None,
          *, kind: str = "draft") -> tuple[Signoff, list[str]]:
    """交付前闸门。返回 `(签署, 提醒项)`；不满足条件直接抛 `DeliveryRefused`。"""
    if kind not in KINDS:
        raise DeliveryRefused([f"kind 必须是 {list(KINDS)} 之一，当前「{kind}」"])
    if not isinstance(review, Mapping):
        raise DeliveryRefused(["review 必须是对象（产品核对/财报核验的结构化结果）"])
    signed = parse_signoff(signoff)

    reasons: list[str] = []
    verdict = _verdict_of(review)
    if verdict in ("blocked", "block", "fail", "failed"):
        reasons.append(f"结论为「{verdict}」：被拦下的材料不装订成交付物")
    if not review:
        reasons.append("review 为空：没有可交付的内容")

    warnings: list[str] = []
    if kind == "formal" and review.get("human_reviewed") is not True:
        reasons.append("正式交付要求 human_reviewed=true；当前人工逐条复核为 0 条，"
                       "只能出草稿")
    if kind == "draft" and review.get("human_reviewed") is not True:
        warnings.append("本次为草稿：文件首页会印「未经人工逐条复核」水印")
    if reasons:
        raise DeliveryRefused(reasons)
    return signed, warnings


def render_markdown(review: Mapping[str, object], signed: Signoff, *, kind: str,
                    digest: str, generated_at: str) -> str:
    """生成 Markdown 正文。措辞固定，避免每次交付长得都不一样。"""
    lines: list[str] = []
    title = str(review.get("title") or review.get("product_name") or "核对结果")
    lines.append(f"# {title} —— 核对交付（{'草稿' if kind == 'draft' else '正式'}）")
    lines.append("")
    if kind == "draft":
        lines.append(f"> **{DRAFT_WATERMARK}**")
        lines.append("")
    lines.append(f"- 生成时间：{generated_at}")
    lines.append(f"- 内容摘要（SHA256 前 16 位）：`{digest[:16]}`")
    lines.append(f"- 交付类型：{kind}")
    lines.append("")

    verdict = _verdict_of(review)
    if verdict:
        lines.append("## 一、结论")
        lines.append("")
        lines.append(f"结论状态：**{verdict}**")
        headline = review.get("headline")
        if headline and headline != verdict:
            lines.append("")
            lines.append(str(headline))
        lines.append("")

    findings = review.get("findings") or review.get("identity_findings") or []
    if isinstance(findings, list) and findings:
        lines.append("## 二、逐条发现")
        lines.append("")
        lines.append("| 编号 | 级别 | 字段 | 说明 |")
        lines.append("|---|---|---|---|")
        for item in findings:
            if not isinstance(item, Mapping):
                continue
            lines.append("| {code} | {level} | {field} | {message} |".format(
                code=str(item.get("code") or ""), level=str(item.get("level") or ""),
                field=str(item.get("field") or ""),
                message=str(item.get("message") or "").replace("|", "\\|")))
        lines.append("")

    elements = review.get("elements") or {}
    if isinstance(elements, Mapping) and elements.get("checked"):
        lines.append("## 三、已核对要素")
        lines.append("")
        lines.append("、".join(str(x) for x in elements["checked"]))
        lines.append("")

    suitability = review.get("suitability") or {}
    if isinstance(suitability, Mapping) and suitability.get("verdict"):
        lines.append("## 四、适当性")
        lines.append("")
        lines.append(f"匹配结论：**{suitability['verdict']}**")
        for reason in suitability.get("reasons") or ():
            lines.append(f"- {reason}")
        for gap in suitability.get("gaps") or ():
            lines.append(f"- 缺字段：{gap}")
        lines.append("")

    boundary = review.get("boundary")
    if boundary:
        lines.append("## 五、边界说明")
        lines.append("")
        if isinstance(boundary, (list, tuple)):
            lines.extend(f"- {item}" for item in boundary)
        else:
            lines.append(str(boundary))
        lines.append("")

    lines.append("## 六、签署")
    lines.append("")
    lines.append(f"- 确认人：{signed.reviewer}")
    lines.append(f"- 决定：{signed.decision}")
    lines.append(f"- 时间：{signed.signed_at}")
    if signed.note:
        lines.append(f"- 备注：{signed.note}")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(f"本文件由 {CONTRACT} 生成；正文与同目录下的 JSON 逐字节对应，"
                 f"摘要 `{digest}`。修改正文后摘要即不匹配。")
    return "\n".join(lines) + "\n"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write(review: Mapping[str, object], signoff: Mapping[str, object] | None, out_dir,
          *, kind: str = "draft", title: str | None = None,
          clock=time.strftime) -> dict:
    """执行交付：先闸门、再渲染、最后独占写盘。

    返回的 `paths` / `sha256` / `bytes` 是这次交付的**过程证据**；
    它证不了"结论正确"，只证"这个文件是这时候按这份内容写出来的"。
    """
    signed, warnings = check(review, signoff, kind=kind)
    payload = dict(review)
    if title:
        payload["title"] = title
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    digest = _sha256(canonical.encode("utf-8"))
    generated_at = clock("%Y-%m-%dT%H:%M:%S")
    stamp = clock("%Y%m%dT%H%M%S")
    body_md = render_markdown(payload, signed, kind=kind, digest=digest,
                              generated_at=generated_at)
    body_json = json.dumps({"contract": CONTRACT, "kind": kind,
                            "generated_at": generated_at, "digest": digest,
                            "signoff": signed.as_dict(), "review": payload,
                            "note": "摘要按 review 的规范化 JSON 计算；不是结论正确性的证明"},
                           ensure_ascii=False, indent=2, default=str) + "\n"

    directory = Path(out_dir)
    directory.mkdir(parents=True, exist_ok=True)
    slug = _SLUG.sub("-", str(payload.get("title") or "deliverable")).strip("-")[:40]
    slug = slug or "deliverable"
    base = f"{slug}-{stamp}-{digest[:8]}"

    written: list[str] = []
    sizes: dict[str, int] = {}
    hashes: dict[str, str] = {}
    # 独占创建：同名就报错。覆盖会让"上一版长什么样"永久消失。
    for suffix, text in ((".md", body_md), (".json", body_json)):
        target = directory / (base + suffix)
        try:
            with open(target, "x", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        except FileExistsError as exc:
            raise DeliveryRefused([f"目标文件已存在：{target}；不覆盖，请换目录"]) from exc
        raw = text.encode("utf-8")
        written.append(str(target))
        sizes[str(target)] = len(raw)
        hashes[suffix.lstrip(".")] = _sha256(raw)

    return {"contract": CONTRACT, "status": "written", "kind": kind,
            "paths": written, "bytes": sizes, "sha256": hashes,
            "digest": digest, "generated_at": generated_at,
            "signoff": signed.as_dict(), "warnings": warnings,
            "human_reviewed": review.get("human_reviewed") is True,
            "note": "文件已落盘；这只证明写成功了，不证明结论被复核过"}


def to_bundle(review: Mapping[str, object], signoff: Mapping[str, object] | None,
             *, kind: str = "draft") -> dict:
    """只算不写：界面上先看"能不能交、会写成什么"，再点确认。"""
    signed, warnings = check(review, signoff, kind=kind)
    payload = dict(review)
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    digest = _sha256(canonical.encode("utf-8"))
    generated_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    return {"contract": CONTRACT, "status": "ready", "kind": kind,
            "digest": digest, "generated_at": generated_at,
            "signoff": signed.as_dict(), "warnings": warnings,
            "preview": render_markdown(payload, signed, kind=kind, digest=digest,
                                       generated_at=generated_at),
            "note": "这是预览，还没有写任何文件"}


def atomic_note(path: str) -> str:
    """给页面用的一句短说明（等价文件身份）。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        return "文件不可读"
    return f"{Path(path).name}（{size} 字节）"

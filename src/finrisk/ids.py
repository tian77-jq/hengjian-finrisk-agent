"""稳定 ID 规约。

规则：
- ID 由**内容**哈希得出（任务内语义键 / 输入引用），不含修订号与时间戳；
- 修订号只出现在 `REV-{fact_id}-r{NNN}`；
- ID 一经分配永不复用；被替代的对象改状态，不改 ID。
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import date


def _h(*parts: str, n: int = 16) -> str:
    raw = "|".join(parts).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:n]


def issuer_id(*, credit_code: str | None = None, market: str | None = None,
              code: str | None = None) -> str:
    if credit_code:
        return f"ISS-{credit_code}"
    if market and code:
        return f"ISS-{market}:{code}"
    raise ValueError("issuer_id 需要 credit_code 或 (market, code)")


def listing_id(market: str, code: str) -> str:
    if not market or not code:
        raise ValueError("listing_id 需要 market 与 code")
    return f"LST-{market.upper()}:{code}"


def entity_id(issuer: str, basis: str, sub_code: str | None = None) -> str:
    base = f"ENT-{issuer}::{basis}"
    return f"{base}::{sub_code}" if sub_code else base


def task_id(seed: str | None = None) -> str:
    return f"TSK-{uuid.uuid4().hex[:16]}" if seed is None else f"TSK-{_h('task', seed)}"


def run_id(seed: str | None = None) -> str:
    return f"RUN-{uuid.uuid4().hex[:16]}" if seed is None else f"RUN-{_h('run', seed)}"


def doc_id(task: str, listing: str, report_type: str, period_start: date, period_end: date,
           variant_no: int = 1) -> str:
    """文档身份带任务作用域：同一份 PDF 在两个任务里是两条独立登记，
    底层文件仍按 sha256 内容寻址去重（`store/files.py`）。"""
    ps = period_start.isoformat() if hasattr(period_start, "isoformat") else str(period_start)
    pe = period_end.isoformat() if hasattr(period_end, "isoformat") else str(period_end)
    return "DOC-" + _h("doc", task, listing, report_type,
                       ps, pe, str(variant_no))


def fact_id(task: str, semantic_key: str) -> str:
    """任务内语义键 → 稳定事实 ID（不含修订号）。"""
    return "FCT-" + _h("fact", task, semantic_key)


def revision_id(fid: str, revision_no: int) -> str:
    if revision_no < 1:
        raise ValueError("revision_no 从 1 开始")
    return f"REV-{fid[4:]}-r{revision_no:03d}"


def evidence_id(doc: str, page: int, block_type: str, anchor: str) -> str:
    return "EV-" + _h("ev", doc, str(page), block_type, anchor)


def calc_id(task: str, spec_code: str, spec_version: str,
            inputs: list[tuple[str, str, int | None]]) -> str:
    """输入引用含 (role, ref_id, revision_no)，确保"引用具体修订"参与身份。"""
    sig = ";".join(f"{r}:{i}:{n if n is not None else '-'}" for r, i, n in sorted(inputs))
    return "CAL-" + _h("calc", task, spec_code, spec_version, sig)


def claim_id(task: str, seq: int, text: str) -> str:
    return "CLM-" + _h("claim", task, str(seq), text)


def review_id(task: str, claim: str, seq: int, basis_hash: str) -> str:
    """复核事件身份 = (任务, 线索, 事件序号, 依据摘要)。

    序号进入身份，同一依据下第二次复核不会与第一次撞主键。
    """
    return "RVW-" + _h("review", task, claim, str(seq), basis_hash)


def patch_id(task: str, request_key: str, payload_hash: str) -> str:
    """补丁身份 = (任务, **逻辑请求身份**, 内容摘要)。

    逻辑请求身份用 idem_key（缺省时用任务内自增序号），
    因此"内容相同但属于两次请求"不会被合并成同一条补丁。
    """
    return "PAT-" + _h("patch", task, request_key, payload_hash)


def execution_id(run: str, node: str, seq: int) -> str:
    return "TEX-" + _h("exec", run, node, str(seq))


def snapshot_id(task: str, kind: str, digest: str, seq: int) -> str:
    """快照身份 = (任务, 类型, 内容摘要, 序号)。

    同内容同序号重放得到同一快照；内容变了一定是新快照，绝不覆盖旧产物。
    """
    return "SNP-" + _h("snapshot", task, kind, digest, str(seq))


def candidate_id(task: str, fact: str, doc: str, value: str, raw: str) -> str:
    return "CND-" + _h("candidate", task, fact, doc, value, raw)


def assumption_id(task: str, fact: str, value: str, reason: str) -> str:
    return "ASM-" + _h("assumption", task, fact, value, reason)


def research_context_id(task: str, version: int) -> str:
    """研究上下文身份 = (任务, 版本)。版本类似文档 variant：内容演进由版本承载，
    旧版本行保留可回读，不覆盖。"""
    return "RCTX-" + _h("rctx", task, str(version))


def research_pair_id(task: str, version: int, metric: str, relation: str,
                     current_ref: tuple[str, int], base_ref: tuple[str, int]) -> str:
    """比较关系身份 = (任务, 上下文版本, 指标, 关系, 本期/基期事实修订引用)。"""
    return "RPAIR-" + _h("rpair", task, str(version), metric, relation,
                         current_ref[0], str(current_ref[1]),
                         base_ref[0], str(base_ref[1]))

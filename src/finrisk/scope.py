"""Phase 4H T1：有版本的「查看/解释对象范围」契约。

职责边界（与 docs/Phase4H-Contract.md 一致）：
- Jev 只回答**受限结构化问题**（全部 / 指定对象集合 / 未知、以及每个可引用对象
  是否被明确选中或排除）；开放语义由模型判断，不从关键词/正则猜。
- 代码负责：序号 → 真实 ref_id 的绑定、当前任务成员资格、类型、当前有效修订、
  呈现清单版本（指纹）、冲突与截断检查，以及最终范围过滤。
- 本模块不写库、不调用模型、不重定义 Fact/Task 等核心对象；复用
  `intent.Referable` 的 ordinal/ref_id/revision_no 语义。

`all` 只在模型明确选择「当前任务全部」时成立；缺目标、未知、指纹不符、
跨任务引用、过期序号清单、既选中又排除 → 一律 `unresolved`，由入口返回具体
澄清，不返回全量事实并声称完成。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Iterable, Mapping, Sequence

SCOPE_CONTRACT_VERSION = "target-scope-v1"
SCOPE_POLICY_VERSION = "target-scope-policy-v1"
#: Noul 对称分界，只用于「是否明确」判断；不是模型准确率阈值，未经标定。
NOUL_DECISION_BOUNDARY = 0.5
FINGERPRINT_CHARS = 20


class ScopeKind(StrEnum):
    ALL = "all"
    REFS = "refs"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True, slots=True)
class ScopeRef:
    """本次呈现清单里的一项（复用 Referable 的字段含义，不新建域对象）。"""

    ordinal: int                  # 1 基，绑定本次呈现清单
    kind: str                     # fact | claim | document | snapshot
    ref_id: str
    revision_no: int | None = None
    short: str = ""

    def as_dict(self) -> dict:
        return {"ordinal": self.ordinal, "kind": self.kind,
                "ref_id": self.ref_id, "revision_no": self.revision_no}


def _canonical(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)


def registry_fingerprint(task_id: str, task_version: int | None,
                         refs: Sequence[ScopeRef]) -> str:
    """呈现清单身份：任务版本或任一对象/修订变化都会让旧序号答案失效。"""
    body = {
        "contract": SCOPE_CONTRACT_VERSION,
        "policy": SCOPE_POLICY_VERSION,
        "task_id": task_id,
        "task_version": task_version,
        "refs": [{"ordinal": r.ordinal, "kind": r.kind, "ref_id": r.ref_id,
                  "revision_no": r.revision_no} for r in refs],
    }
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()[:FINGERPRINT_CHARS]


def scope_question_id(fp: str) -> str:
    return f"q_target_scope::{fp}"


def pick_question_id(fp: str, ordinal: int) -> str:
    return f"q_target_pick::{fp}::{ordinal}"


def drop_question_id(fp: str, ordinal: int) -> str:
    return f"q_target_drop::{fp}::{ordinal}"


def build_target_questions(refs: Sequence[ScopeRef], fp: str) -> dict:
    """同一 Jev 请求内的受限问题；question_id 绑定呈现清单指纹。

    选项/问题都由真实 ref 注册表构造，不发送金额、全文 PDF 或测试答案；
    描述里只给 ordinal，具体对象身份由 state.referable 提供。
    """
    questions: dict[str, dict] = {
        scope_question_id(fp): {
            "type": "choice",
            "instructions": (
                "只判断本次要查看或解释的**对象范围**。用户明确要求当前任务的"
                "全部事实/指标时选 all；明确点名若干对象、序号、或明确排除其他项时"
                "选 refs；指代不明、否定与操作混在一起、对象缺失、或无法可靠消歧时"
                "选 unknown。不要判断数值、原因、结论或是否允许修改。"),
            "criteria": {
                "all": "明确要求当前任务的全部事实/指标，没有限定或排除某一项",
                "refs": "明确指定了本次要看或要解释的一个或若干个具体对象",
                "unknown": "目标不明、指代没有指向、冲突或输入被截断，不能可靠选择",
            },
        },
    }
    for r in refs:
        questions[pick_question_id(fp, r.ordinal)] = {
            "type": "noul",
            "instructions": (
                f"原话是否明确要求把 state.referable 中 ordinal={r.ordinal} 的对象"
                "作为本次查看/解释的对象？只包含明确点名、序号或「这一项」有清晰"
                "指向的情况；排除项、否定项和未提及项都回答接近 0。"),
        }
        questions[drop_question_id(fp, r.ordinal)] = {
            "type": "noul",
            "instructions": (
                f"原话是否明确排除或否定 state.referable 中 ordinal={r.ordinal} 的"
                "对象（例如「其他指标不要」「不要看这一项」）？只判断排除语义，"
                "不把「不要改值」这类禁止修改当成排除对象。"),
        }
    return questions


@dataclass(frozen=True, slots=True)
class TargetAnswer:
    """Jev 受限答案经代码归一化后的结构（不是自由文本）。"""

    scope: str = ScopeKind.UNRESOLVED.value
    picks: tuple[ScopeRef, ...] = ()
    drops: tuple[ScopeRef, ...] = ()
    registry_hash: str = ""
    reason: str = ""

    def as_dict(self) -> dict:
        return {"contract": SCOPE_CONTRACT_VERSION, "scope": self.scope,
                "picks": [r.as_dict() for r in self.picks],
                "drops": [r.as_dict() for r in self.drops],
                "registry_hash": self.registry_hash, "reason": self.reason}

    @classmethod
    def from_dict(cls, data: Mapping, refs: Sequence[ScopeRef]) -> "TargetAnswer":
        """服务层从同一份结构化视图恢复答案；对象仍按 registry 重建，不接受自由文本。"""
        by_id = {r.ref_id: r for r in refs}
        def restore(key: str) -> tuple[ScopeRef, ...]:
            out = []
            for item in data.get(key) or ():
                if not isinstance(item, Mapping):
                    continue
                rid = str(item.get("ref_id") or "")
                if rid in by_id:
                    out.append(by_id[rid])
            return tuple(out)
        return cls(scope=str(data.get("scope") or ScopeKind.UNRESOLVED.value),
                   picks=restore("picks"), drops=restore("drops"),
                   registry_hash=str(data.get("registry_hash") or ""),
                   reason=str(data.get("reason") or ""))


def parse_target_answers(answers: Mapping[str, Mapping], refs: Sequence[ScopeRef],
                         fp: str) -> TargetAnswer:
    """按 question_id 关联答案；任一必需判断未 ok 都不形成可靠范围。"""
    scope_ans = answers.get(scope_question_id(fp)) or {}
    reason: list[str] = []
    if scope_ans.get("status") != "ok" or scope_ans.get("type") != "choice":
        return TargetAnswer(reason="范围种类问题未解决（缺答案/类型不符/未 ok）",
                            registry_hash=fp)
    choice = str(scope_ans.get("choice") or "")
    if choice == "all":
        scope = ScopeKind.ALL.value
    elif choice == "refs":
        scope = ScopeKind.REFS.value
    elif choice == "unknown":
        return TargetAnswer(reason="模型明确表示目标未知，需澄清", registry_hash=fp)
    else:
        return TargetAnswer(reason=f"非法范围选项 {choice!r}，需澄清", registry_hash=fp)

    picks: list[ScopeRef] = []
    drops: list[ScopeRef] = []
    for r in refs:
        for qid, bucket in ((pick_question_id(fp, r.ordinal), picks),
                            (drop_question_id(fp, r.ordinal), drops)):
            ans = answers.get(qid) or {}
            value = ans.get("noul")
            if ans.get("status") != "ok" or ans.get("type") != "noul" \
                    or not isinstance(value, (int, float)) \
                    or isinstance(value, bool):
                reason.append(f"{qid}: 对象判断未解决，按未知处理")
                continue
            if value >= NOUL_DECISION_BOUNDARY:
                bucket.append(r)
    return TargetAnswer(scope=scope, picks=tuple(picks), drops=tuple(drops),
                        registry_hash=fp, reason="；".join(reason))


@dataclass(frozen=True, slots=True)
class ResolvedScope:
    """代码最终裁定的对象范围；入口、CLI、页面、模型输入共用这一份。"""

    contract: str = SCOPE_CONTRACT_VERSION
    kind: str = ScopeKind.UNRESOLVED.value
    requested_refs: tuple[str, ...] = ()
    dependency_refs: tuple[str, ...] = ()
    excluded_refs: tuple[str, ...] = ()
    ordinal_basis: str = ""
    task_id: str = ""
    task_version: int | None = None
    resolution: str = "unresolved"
    reason: str = ""
    ref_details: tuple[dict, ...] = field(default_factory=tuple)

    @property
    def usable(self) -> bool:
        return self.kind != ScopeKind.UNRESOLVED.value

    @property
    def all_ref_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.requested_refs + self.dependency_refs))

    def as_dict(self) -> dict:
        return {
            "contract": self.contract, "kind": self.kind,
            "requested_refs": list(self.requested_refs),
            "dependency_refs": list(self.dependency_refs),
            "excluded_refs": list(self.excluded_refs),
            "ordinal_basis": self.ordinal_basis,
            "task_id": self.task_id, "task_version": self.task_version,
            "resolution": self.resolution, "reason": self.reason,
            "ref_details": [dict(x) for x in self.ref_details],
        }


def _unresolved(task_id: str, task_version: int | None, fp: str,
                reason: str, *, resolution: str = "code_rejected") -> ResolvedScope:
    return ResolvedScope(kind=ScopeKind.UNRESOLVED.value, ordinal_basis=fp,
                         task_id=task_id, task_version=task_version,
                         resolution=resolution, reason=reason)


def resolve_scope(*, task_id: str, task_version: int | None,
                  refs: Sequence[ScopeRef], answer: TargetAnswer,
                  live_refs: Mapping[str, Mapping]) -> ResolvedScope:
    """权威判定：模型建议 + 当前任务的真实注册表 → 可用范围或具体澄清。

    `live_refs` = {ref_id: {"kind", "revision_no", "short"}}，由服务端从当前
    任务的当前有效修订构造；任何不在其中的引用都是未知/跨任务引用。
    """
    fp = registry_fingerprint(task_id, task_version, refs)
    if answer.registry_hash and answer.registry_hash != fp:
        return _unresolved(task_id, task_version, fp,
                           "序号清单指纹已变化（任务版本或对象/修订变更），旧序号答案失效；请重新指定对象",
                           resolution="stale_registry")
    if not refs:
        return _unresolved(task_id, task_version, fp,
                           "当前任务没有可引用对象，无法解析目标范围")
    if answer.scope == ScopeKind.ALL.value:
        if answer.picks or answer.drops:
            return _unresolved(task_id, task_version, fp,
                               "既声明查看全部、又明确选中或排除了具体对象；范围冲突，需澄清")
        if answer.reason:
            return _unresolved(task_id, task_version, fp,
                               "全部范围下仍存在未解决的对象判断：" + answer.reason)
        return ResolvedScope(
            kind=ScopeKind.ALL.value,
            requested_refs=tuple(r.ref_id for r in refs),
            excluded_refs=(), ordinal_basis=fp, task_id=task_id,
            task_version=task_version, resolution="jev_all_code_validated",
            reason="模型明确要求当前任务全部事实；代码核对呈现清单与任务版本",
            ref_details=tuple(r.as_dict() for r in refs))
    if answer.scope != ScopeKind.REFS.value:
        return _unresolved(task_id, task_version, fp,
                           answer.reason or "目标对象不明确，未返回全部事实")

    picks = tuple(dict.fromkeys(r.ref_id for r in answer.picks))
    drops = tuple(dict.fromkeys(r.ref_id for r in answer.drops))
    if not picks:
        return _unresolved(task_id, task_version, fp,
                           "声明了指定对象集合，但没有给出任何明确对象；请点名指标或序号")
    overlap = tuple(r for r in picks if r in drops)
    if overlap:
        return _unresolved(task_id, task_version, fp,
                           f"同一对象既被选中又被排除：{list(overlap)}；需澄清")
    if answer.reason:
        # 局部对象判断缺失不扩成全量：宁可澄清，不把未判断对象当成已选中。
        pass
    registry_ids = {r.ref_id: r for r in refs}
    details: list[dict] = []
    for rid in picks:
        reg = registry_ids.get(rid)
        live = live_refs.get(rid)
        if reg is None or live is None:
            return _unresolved(task_id, task_version, fp,
                               f"引用 {rid} 不属于当前任务或不在本次呈现清单中（不猜选第一项）")
        if reg.kind != "fact" or str(live.get("kind")) != "fact":
            return _unresolved(task_id, task_version, fp,
                               f"引用 {rid} 类型不是本次可查看的事实对象")
        if reg.revision_no is not None and live.get("revision_no") is not None \
                and reg.revision_no != live.get("revision_no"):
            return _unresolved(task_id, task_version, fp,
                               f"引用 {rid} 的修订号已变化（{reg.revision_no} → "
                               f"{live.get('revision_no')}），请重新指定对象",
                               resolution="stale_revision")
        details.append({**reg.as_dict(), "current_revision_no": live.get("revision_no"),
                        "short": str(live.get("short") or reg.short)})
    all_ids = tuple(r.ref_id for r in refs)
    return ResolvedScope(
        kind=ScopeKind.REFS.value, requested_refs=picks,
        dependency_refs=(),
        excluded_refs=tuple(r for r in all_ids if r not in picks),
        ordinal_basis=fp, task_id=task_id, task_version=task_version,
        resolution="jev_refs_code_validated",
        reason="模型给出受限对象选择；代码核对成员资格、类型、修订与清单版本",
        ref_details=tuple(details))


def explicit_scope(*, task_id: str, task_version: int | None,
                   refs: Sequence[ScopeRef], requested: Iterable[str],
                   live_refs: Mapping[str, Mapping], kind: str) -> ResolvedScope:
    """显式入口（CLI/HTTP 结构化参数）：不经过 Jev，但走同一代码校验。

    `kind` 只允许 all / refs；refs 必须逐一属于当前任务且清单指纹内。
    """
    fp = registry_fingerprint(task_id, task_version, refs)
    if kind == ScopeKind.ALL.value:
        return ResolvedScope(
            kind=ScopeKind.ALL.value,
            requested_refs=tuple(r.ref_id for r in refs),
            ordinal_basis=fp, task_id=task_id, task_version=task_version,
            resolution="explicit_mode_all",
            reason="显式整任务按钮/参数；未做自然语言目标消歧",
            ref_details=tuple(r.as_dict() for r in refs))
    if kind != ScopeKind.REFS.value:
        return _unresolved(task_id, task_version, fp,
                           f"显式范围必须是 all 或 refs，收到 {kind!r}")
    wanted = tuple(dict.fromkeys(str(x) for x in requested))
    if not wanted:
        return _unresolved(task_id, task_version, fp,
                           "显式 refs 范围没有给出任何对象 ID")
    answer = TargetAnswer(scope=ScopeKind.REFS.value,
                          picks=tuple(r for r in refs if r.ref_id in wanted),
                          registry_hash=fp)
    if len(answer.picks) != len(wanted):
        return _unresolved(task_id, task_version, fp,
                           "显式范围含不属于当前任务或本次呈现清单的引用")
    out = resolve_scope(task_id=task_id, task_version=task_version, refs=refs,
                        answer=answer, live_refs=live_refs)
    if not out.usable:
        return out
    return replace(out, resolution="explicit_refs_code_validated",
                   reason="显式对象集合；代码核对成员资格、类型与修订")


def material_closure(requested, fact_ids, calculations, *, expand_related=True):
    """Resolve once from trusted dependency IDs; never inspect model prose.

    Only calculations depending on an originally requested fact are selected.
    Their upstream calculations/facts are retained; cycles/missing inputs are
    excluded rather than completed from unrelated material.
    With expansion disabled, a calculation may use only explicitly requested facts.
    """
    requested = set(requested) & set(fact_ids)
    by_id = {c["calc_id"]: c for c in calculations}
    memo = {}

    def upstream(cid, visiting):
        if cid in visiting:
            return None
        if cid in memo:
            return memo[cid]
        facts, calcs = set(), {cid}
        for item in by_id[cid]["inputs"]:
            rid = item["ref_id"]
            if rid in fact_ids:
                facts.add(rid)
            elif rid in by_id:
                found = upstream(rid, visiting | {cid})
                if found is None:
                    memo[cid] = None
                    return None
                facts |= found[0]
                calcs |= found[1]
            else:
                memo[cid] = None
                return None
        memo[cid] = (facts, calcs)
        return memo[cid]

    keep_facts, keep_calcs = set(requested), set()
    for cid in by_id:
        found = upstream(cid, set())
        if (found is not None and found[0] & requested
                and (expand_related or found[0] <= requested)):
            keep_facts |= found[0]
            keep_calcs |= found[1]
    return frozenset(keep_facts), frozenset(keep_calcs)

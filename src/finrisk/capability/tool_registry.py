"""工具注册表：结构化登记 + fail-closed 参数闸门 + 人工确认闸门。

它解决什么问题
--------------
"工具调用"最容易出的错不是调不通，而是**参数不全也照跑、写操作不确认就落库**。
这里把两件事做成代码而不是约定：

1. `validate()` 按登记的参数 schema 校验，缺字段、类型错、枚举外的值一律拒绝，
   并返回**具体到字段**的原因（不是 "参数错误"）。
2. `invoke()` 对 `side_effect != "read"` 的工具要求显式 `human_confirmed=True`，
   否则拒绝执行——与项目"决定只能由人给"的口径一致。

边界：本模块**没有**接入任何模型的 function calling，也不发起外部请求。
`catalog()` 输出的 JSON Schema 可直接喂给支持 function calling 的模型，但
"接进去了"这句话不能写——真实接入要有真实请求证据。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Callable, Mapping

CONTRACT = "tool-registry-v1"

SIDE_EFFECTS = ("read", "write", "external")

_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,), "integer": (int,), "number": (int, float),
    "boolean": (bool,), "object": (dict,), "array": (list,),
}


class ToolCallRejected(Exception):
    """调用被拒。`reasons` 是逐条原因，不允许被上层吞掉改成 "调用失败"。"""

    def __init__(self, tool: str, reasons: list[str]) -> None:
        super().__init__(f"{tool}: " + "; ".join(reasons))
        self.tool = tool
        self.reasons = reasons


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    side_effect: str
    params: Mapping[str, object]
    handler: Callable[[Mapping[str, object]], object] | None = None
    requires_confirmation: bool = True
    tags: tuple[str, ...] = field(default_factory=tuple)

    def openai_schema(self) -> dict:
        """function calling 用格式。**格式可对接 ≠ 已对接**。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {"type": "object", **dict(self.params)},
            },
        }


# --------------------------------------------------------------------------- #
# 迷你 JSON Schema 校验：只支持本项目实际用到的关键字
# --------------------------------------------------------------------------- #
def _type_ok(value: object, expected: str) -> bool:
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    allowed = _TYPES.get(expected)
    return True if allowed is None else isinstance(value, allowed)


def validate(schema: Mapping[str, object], args: Mapping[str, object]) -> list[str]:
    """返回问题列表；空列表表示通过。"""
    problems: list[str] = []
    props: Mapping[str, Mapping] = schema.get("properties", {}) or {}   # type: ignore[assignment]
    required = schema.get("required", ()) or ()
    if not isinstance(args, Mapping):
        return ["参数必须是对象"]

    for key in required:
        if key not in args:
            problems.append(f"缺少必填参数 {key}")
    if schema.get("additionalProperties") is False:
        for key in args:
            if key not in props:
                problems.append(f"不接受未登记参数 {key}")

    for key, value in args.items():
        spec = props.get(key)
        if not spec:
            continue
        expected = spec.get("type")
        if expected and not _type_ok(value, str(expected)):
            problems.append(f"{key} 类型应为 {expected}，实际 {type(value).__name__}")
            continue
        if "enum" in spec and value not in spec["enum"]:
            problems.append(f"{key} 取值必须是 {list(spec['enum'])} 之一")
        if isinstance(value, str):
            if "maxLength" in spec and len(value) > int(spec["maxLength"]):
                problems.append(f"{key} 超长（>{spec['maxLength']}）")
            if "pattern" in spec and not re.search(str(spec["pattern"]), value):
                problems.append(f"{key} 不符合格式 {spec['pattern']}")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in spec and value < spec["minimum"]:
                problems.append(f"{key} 小于最小值 {spec['minimum']}")
            if "maximum" in spec and value > spec["maximum"]:
                problems.append(f"{key} 大于最大值 {spec['maximum']}")
    return problems


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self._calls: list[dict] = []

    def register(self, spec: ToolSpec) -> None:
        if spec.side_effect not in SIDE_EFFECTS:
            raise ValueError(f"side_effect 必须是 {SIDE_EFFECTS} 之一")
        if spec.name in self._tools:
            raise ValueError(f"工具重复登记：{spec.name}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def bind(self, name: str, handler: Callable[[Mapping[str, object]], object]) -> None:
        """给**已登记**契约挂上本地执行器。

        绑定是运行时动作，不是验收结论：绑定成功只说明"调用会走这个函数"，
        真实通道是否可用、请求有没有发出去，要看每次返回值里的
        `status` / `dispatched`。所以这里只改 handler 与标签，
        不动 side_effect 与参数 schema——参数闸门与确认闸门必须与绑定前一致。
        """
        spec = self._tools.get(name)
        if spec is None:
            raise ValueError(f"未登记的工具 {name}：不能给不存在的契约绑定执行器")
        if not callable(handler):
            raise ValueError("执行器必须是可调用对象；用 None 表示未绑定，不要传假函数")
        tags = tuple(t for t in spec.tags if t != "contract_only")
        if "bound" not in tags:
            tags += ("bound",)
        self._tools[name] = replace(spec, handler=handler, tags=tags)

    def bound_names(self) -> list[str]:
        return sorted(n for n in self._tools if self._tools[n].handler is not None)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def catalog(self) -> list[dict]:
        return [self._tools[n].openai_schema() for n in self.names()]

    def describe(self) -> list[dict]:
        return [{"name": t.name, "description": t.description,
                 "side_effect": t.side_effect,
                 "requires_confirmation": t.requires_confirmation,
                 "tags": list(t.tags),
                 "params": dict(t.params)} for t in
                (self._tools[n] for n in self.names())]

    def invoke(self, name: str, args: Mapping[str, object], *,
               human_confirmed: bool = False) -> object:
        spec = self._tools.get(name)
        if spec is None:
            raise ToolCallRejected(name, [f"未登记的工具 {name}"])
        problems = validate(spec.params, args)
        if problems:
            raise ToolCallRejected(name, problems)
        if spec.side_effect != "read" and spec.requires_confirmation and not human_confirmed:
            raise ToolCallRejected(name, [
                f"{name} 的副作用是 {spec.side_effect}，必须显式人工确认后才执行"])
        if spec.handler is None:
            raise ToolCallRejected(name, ["该工具只登记了契约，没有绑定本地执行器"])
        result = spec.handler(args)
        self._calls.append({"tool": name, "side_effect": spec.side_effect,
                            "confirmed": bool(human_confirmed)})
        return result

    def call_log(self) -> list[dict]:
        return list(self._calls)


# --------------------------------------------------------------------------- #
# 默认登记：只用本项目已有的只读视图与记忆，不新增业务写路径
# --------------------------------------------------------------------------- #
def build_default_registry(memory_store=None) -> ToolRegistry:
    reg = ToolRegistry()

    def _task_summary(args):
        from .. import api
        from ..service import Workspace
        ws = Workspace(args["db_path"])
        try:
            task = ws.store.repo.task(args["task_id"])          # type: ignore[attr-defined]
            return api.task_summary(ws, task)
        finally:
            ws.store.close()

    reg.register(ToolSpec(
        name="task_summary",
        description="只读：返回指定任务的摘要（状态、版本、计数）。",
        side_effect="read",
        tags=("read", "core"),
        params={
            "type": "object",
            "properties": {
                "db_path": {"type": "string", "maxLength": 512},
                "task_id": {"type": "string", "maxLength": 64, "pattern": "^[0-9a-zA-Z_-]{4,64}$"},
            },
            "required": ["db_path", "task_id"],
            "additionalProperties": False,
        },
        handler=_task_summary,
    ))

    reg.register(ToolSpec(
        name="export_preview",
        description="只读预览：返回导出前将包含的内容清单（不落盘）。",
        side_effect="read",
        tags=("read",),
        params={
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["draft", "formal"]},
            },
            "required": ["kind"],
            "additionalProperties": False,
        },
        handler=None,
    ))

    if memory_store is not None:
        reg.register(ToolSpec(
            name="memory_recall",
            description="只读：按词法检索历史记忆，返回命中与打分明细。",
            side_effect="read",
            tags=("read", "memory"),
            params={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "maxLength": 500},
                    "k": {"type": "integer", "minimum": 1, "maximum": 20},
                    "task_id": {"type": "string", "maxLength": 64},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
            handler=lambda a: memory_store.recall(
                str(a["query"]), k=int(a.get("k", 5)), task_id=a.get("task_id")),
        ))
        reg.register(ToolSpec(
            name="memory_write",
            description="写记忆（本地文件，不改业务库）；必须人工确认。",
            side_effect="write",
            tags=("write", "memory"),
            params={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "maxLength": 2000},
                    "kind": {"type": "string", "maxLength": 32},
                    "task_id": {"type": "string", "maxLength": 64},
                },
                "required": ["text", "kind"],
                "additionalProperties": False,
            },
            handler=lambda a: memory_store.remember(
                str(a["text"]), kind=str(a["kind"]),
                task_id=a.get("task_id"), scope="task" if a.get("task_id") else "global"),
        ))
    # ---- 检索类工具：只登记契约，执行器未绑定 ------------------------------
    # 为什么先登记：技能层要能声明"这一步需要外部检索"，否则工作流无法判断
    # 自己是否具备执行条件。但**登记不等于接通**——`invoke` 会因为 handler 为空
    # 明确拒绝，对外只能说"契约已登记、执行器未绑定"。
    reg.register(ToolSpec(
        name="web_search",
        description=("外部只读：联网检索公开资料，返回标题/链接/摘要。"
                     "契约已登记，执行器未绑定（真实检索走既有 /web-search 服务，"
                     "不经过本注册表）。"),
        side_effect="read",
        tags=("read", "external", "contract_only"),
        params={
            "type": "object",
            "properties": {
                "query": {"type": "string", "maxLength": 200},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=None,
    ))
    reg.register(ToolSpec(
        name="corpus_search",
        description=("本地只读：在已登记的开发语料/本地知识库中按词法检索。"
                     "契约已登记，执行器未绑定。"),
        side_effect="read",
        tags=("read", "local", "contract_only"),
        params={
            "type": "object",
            "properties": {
                "query": {"type": "string", "maxLength": 200},
                "k": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        handler=None,
    ))
    return reg


def dumps_catalog(reg: ToolRegistry) -> str:
    return json.dumps(reg.catalog(), ensure_ascii=False, indent=2)

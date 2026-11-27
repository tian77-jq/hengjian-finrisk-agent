"""Agent 基础能力层：只做"能被真实调用、能被真实测量"的那一部分。

为什么单独一层
--------------
《Agent 开发经》项目过失第 4 组要求：一个能力不能靠"文档里写了"成立，必须有
**真实产品入口**与**可复现测量**。本包把六项基础能力各自实现成可执行模块，
每项都在下面的 `STATE` 里如实标明"是否已实现、是否已测量、口径边界"，供
对外材料逐字引用——不允许在别处把这些状态升级。

本包**不改变任何业务裁决**：健康检查只读、记忆只存检索用的文字、工具注册表
只做参数校验与人工确认闸门、版本登记只追加记录。真正的写操作仍然只经
`Workspace`（service.py）与 `report.py`。
"""
from __future__ import annotations

#: 六项基础能力的**当前真实状态**。`measured` 为 False 的项不得在对外材料里
#: 写成分数、准确率或 SLA；`note` 必须与实测输出一致。
STATE: dict[str, dict] = {
    "memory": {
        "module": "finrisk.capability.memory",
        "implemented": True,
        "measured": True,
        "kind": "lexical",          # 词法召回，不是向量语义检索
        "note": "跨进程持久化的词法可检索记忆；不做向量化、不宣称语义理解",
    },
    "tool_calling": {
        "module": "finrisk.capability.tool_registry",
        "implemented": True,
        "measured": True,
        "kind": "local_schema_gate",  # 本地参数校验 + 人工确认闸门
        "note": "结构化工具登记与 fail-closed 参数校验；未接入任何模型的 function calling",
    },
    "intent": {
        "module": "finrisk.capability.intent_baseline",
        "implemented": True,
        "measured": True,
        "kind": "deterministic_baseline",  # 确定性规则基线
        "note": "自建小样本标注集上的确定性规则基线；不是 Jev 模型准确率，非独立标注",
    },
    "task_success": {
        "module": "finrisk.capability.task_metrics",
        "implemented": True,
        "measured": True,
        "kind": "local_workspace_aggregate",
        "note": "本地工作区真实库聚合；样本量随本机建过的任务数，不代表生产流量",
    },
    "latency": {
        "module": "finrisk.capability.latency",
        "implemented": True,
        "measured": True,
        "kind": "loopback_probe",   # 本机回环
        "note": "本机回环 HTTP 打点；不含真实模型推理时延，不等于线上 SLO",
    },
    "soak": {
        "module": "finrisk.capability.soak",
        "implemented": True,
        "measured": True,
        "kind": "short_duration_loop",
        "note": "分钟级循环稳定性；未做 7×24 长跑，不得写成「长期不中断已达标」",
    },
}


def state_report() -> dict:
    """给文档与页面用的只读快照。"""
    return {
        "contract": "capability-state-v1",
        "items": STATE,
        "measured_count": sum(1 for v in STATE.values() if v["measured"]),
        "total_count": len(STATE),
        "boundary": "measured=True 只表示本机跑过并留下可复现证据，不表示达到生产门槛",
    }

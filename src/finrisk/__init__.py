"""财报核验与风险线索 Agent —— 确定性内核。

范围：领域对象、事实修订、SQLite 状态存储、确定性计算、事务与门禁、
本地 PDF 抽取、人工复核与正式导出闭环、本地 T6 工作台（回环地址）。

不含：模型调用（含意图决策层的真实实现）、自动公告搜索（T1）、RAG 真实接入、
多租户、公网发布。N2 已完成"已知公告 URL → 受控下载 → 可核验缓存"，且缓存复用/清单校验/
来源登记三入口共用**实际字节**完整性校验（3B.1）；检索客户端按真实知识服务
契约解析、结果须显式映射到清单文档才成为候选证据（`corpus.py`）。
接入金融域的外部候选变更包见 `external_changes/`（未应用、待审批）。
意图决策层只有契约与 `DisabledDecider`（默认关闭），见 `intent.py` / `docs/IntentDecision.md`。
"""
from __future__ import annotations

__version__ = "0.4.1-phase3b1"
CODE_VERSION = __version__

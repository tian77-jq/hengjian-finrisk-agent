# 04/feature-implementation — 功能实现

## 状态：🟡 内核已实现，平台层未接（须据实分"已实现/未实现"）

## 已实现功能（有真实证据）

| 功能 | 证据 | 节点 |
|---|---|---|
| 本地 PDF 抽取与字段口径质检 | `../../dev/finrisk/` Phase 2A；`377 passed` | F2/F3, N2/N3 |
| 确定性计算（可追溯） | `calc/` 模块；`Phase3C.1` 计算规范 | F4, N4, T3 |
| 三方核验与证据链 | `docs/Invariants.md`；导出门禁 | F6, N6 |
| 人工复核 + 正式导出 + 资格隔离 | `cli review/export`；Phase 2B/3A | F7, N7 |
| 候选检索闭环（公开开发语料） | `run-evidence/retrieval-run.json`、`chain-*.log` | N3, T9, P4 |
| 本地 T6 工作台 | `src/finrisk/web/server.py`、`cli serve` | T6 |

## 未实现（⬜，明确标注，勿混入"已完成"）

- 极智平台在线实例 / 产品前端（A5）
- A6 稳定解释、语义支持与独立人工复核待验证，历史调用按批次记录。
- A7b 自动查询选报与 A7c 产品入口整合待接，A7a 已知 URL 下载已有 CLI。
- C4 极智 MCP 授权与调用待验证，T8 本机 stdio 三个只读工具已有实测。
- invest_research / wealth_edu 两类任务（提交方案定为复赛扩展，首版未实现）

## 素材引用

- 工程 README：`../../99-References/engineering/README.md`
- 功能与门禁：`../../dev/finrisk/docs/{Phase2B,Phase3A,Phase3B,Phase3C.1}.md`

## 放置约定：`feature-implementation-v{n}.md`

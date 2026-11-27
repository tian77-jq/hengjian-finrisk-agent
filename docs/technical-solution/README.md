# 04/technical-solution — 技术方案

## 状态：🟡 素材齐，待按复赛模板整合

## 内容要点

- 三层架构：流程层 / 工具适配层 / 模型调用层（T3 确定性计算+编排，T4 模型解释，T9 检索）。
- 核心链路：F1 任务单 → F2 取数 → F3 口径质检 → F4 确定性计算 → F5 解释 → F6 三方核验 → F7 人工复核导出。
- 三处创新（提交方案设计贡献，须由实现支撑）：确定性计算与模型解释分层+三方门禁；字段级口径质检；流程/工具/模型分层+三类任务共享+平台迁移适配。
- 平台映射：N1→P3；N2→P5/T9/P4；N3→T9/P4；N4→P3且保留T3；N5→P1/P2+T9/P4；N6→P3；N7→P3/P4/T9（详见 `../../99-References/rules/SUBMISSION_BASELINE.md` §5）。

## 素材引用

- 架构图 1–7：`../../ECV2026-财报核验风险线索Agent/架构图{1..7}_*.*`
- 工程证据：`../../01-RunnableAgent/run-evidence/Phase3C.1-evidence-report.md`、`retrieval-run.json`
- 设计文档：`../../dev/finrisk/docs/{DomainModel,IntentDecision,Invariants,Phase3A,Phase3C.1}.md`

## 诚实标注

- 以能力登记为准。本机只读 MCP、历史模型回执、已知 URL 下载各有独立范围；WorkflowRunner、自动取数整合与极智平台仍有缺口。
- 演进须列"提交方案/实际实现/变更原因/验证证据/兼容性"。

## 放置约定：`technical-solution-v{n}.md`

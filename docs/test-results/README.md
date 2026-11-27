# 04/test-results — 测试结果

## 状态：🟡 已有工程测试 + 浏览器验证，缺复赛口径汇总

## 已记录真实结果

| 测试 | 结果 | 来源 |
|---|---|---|
| 工程单测/集成 | `377 passed`（本机约 138s） | `../../99-References/engineering/README.md`、`docs/TestPlan.md` |
| 浏览器检查 3A | 26/26 | `../../dev/finrisk/docs/screenshots/`（Phase 3A） |
| 浏览器检查 3B | 6/6 | 同上 |
| 浏览器端到端（Phase 3C.1） | 30/30（含 N-fail 反例、诱饵 mtime 反例） | `../../01-RunnableAgent/run-evidence/browser_check-30of30.json` |
| 候选检索链路 | run_id 实测、3 accepted、回执 ok、健康绑定同版本 | `../../01-RunnableAgent/run-evidence/retrieval-run.json`、`chain-build-retrieve-health.log` |

## 测试覆盖维度（据 `RAG_DEVELOPMENT_CORPUS.md` §4）

正常相关召回、未命中、命中不支持结论、错主体、错期间/过期版本、单位与否定范围、部分支持、多源冲突、过滤隔离、服务失败。

## 待补（复赛口径汇总）

- 单份财报 risk_review 端到端任务完成率、数字正确率、来源完整率、人工修改量、单份耗时。
- 异常/阻断/恢复/人工回退记录表。
- 与"通用工具直接完成"的受控对照（同模型、同数据权限、同任务条件）。

## 诚实原则

- 测试数量≠完整产品覆盖；未跑模型/未做真实人工复核/未接赛事语料须明示。
- 首跑、重试、阻塞、未跑分别留痕；不平均掩盖关键失败。

## 放置约定：`test-results-v{n}.md` + 原始日志归档

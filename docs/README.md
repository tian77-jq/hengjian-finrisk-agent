# ④ 项目说明材料

> 复赛要求：介绍**应用场景、技术方案、功能实现、测试结果及应用价值**。
> 本类按上述五个维度分子目录，便于评审按维度查阅；当前为 🟡（素材齐，待按复赛模板整合）。

## 五维结构

| 子目录 | 维度 | 状态 | 关联节点 |
|---|---|---|---|
| `application-scenario/` | 应用场景 | 🟡 素材齐，待整合 | F1, N1, G1 |
| `technical-solution/` | 技术方案 | 🟡 素材齐，待整合 | T1–T9, P1–P7 |
| `feature-implementation/` | 功能实现 | 🟡 内核已实现，平台层未接 | F1–F7 |
| `test-results/` | 测试结果 | 🟡 已有 377 passed + 浏览器 32/32，缺复赛口径汇总 | — |
| `application-value/` | 应用价值 | ⬜ 待撰写（不虚构） | — |

## 素材来源（引用，不搬运）

- 工程自述：`../99-References/engineering/README.md`（版本、边界、测试现状）。
- 近期证据报告：`../99-References/engineering/docs/Phase3C.1.md`、`Phase3C.md`。
- 初赛已交：创意说明书、事实与证据清单、架构图 1–7（`../../ECV2026-财报核验风险线索Agent/`）。
- 提交基线/约束：`../99-References/rules/SUBMISSION_BASELINE.md`、`../99-References/rules/AGENTS.md`、`../99-References/rules/DEVELOPMENT_ACCEPTANCE_RULES.md`、`../99-References/rules/RAG_DEVELOPMENT_CORPUS.md`。
- 运行证据：`../01-RunnableAgent/run-evidence/`。

## 诚实写作红线（来自持续约束）

- 已实现 / 未实现**分别写**，不得把"设计已备/计划支持"写成"已完成"。
- 不虚构客户、试点、收益、奖项、市场份额；第三方评测分数≠本项目准确率。
- 验收指标（任务完成率/数字正确率/来源完整率/人工修改量/单份耗时）须有真实分母与证据。
- 模型、在线取数、平台前端、MCP 当前未接入，须明示为"待复赛平台承载/待接入"。

## 放置约定

- 每维度主文档 `<dim>-v{n}.md`（如 `technical-solution-v1.md`）。
- 升版与状态变更同步 `00-INDEX.md` D 系列与 `../05-Iteration/versions.md`。

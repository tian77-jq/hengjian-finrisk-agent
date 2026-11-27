# 技术方案（复赛版 v2 · v0.3 事实校准）

> **状态**：内部草稿，非提交就绪。v1 保留不覆盖。
> **修订依据**：① v1 把 G4/G5 简写成「计算/证据」，与初赛固定含义不符（G4=解释与证据约束，G5=一致性核验）；② 本地候选检索被当作平台 P4 证据；③ 在线取数全写「没有」，忽略 `sources-fetch` 已知 URL 下载/缓存/校验；④ 「设计有文件」与「设计完整可执行」混写，CLI 脚本集合被暗示为完整 Workflow；⑤ 跨目录引用断链。
> **状态单一来源**：`../../00-CAPABILITY-REGISTER.md`（CAP 表）。

## 1. 固定编号（按 `../../99-References/rules/SUBMISSION_BASELINE.md` §4–§5，不改写）

| 编号 | 固定含义 |
|---|---|
| G1 / G2 / G3 | 输入解析与任务单 / 取得披露 PDF 与来源元数据 / 逐字段口径核对 |
| **G4** | **F5·N5 解释与证据约束**：HY4 基于已核实指标与披露片段，输出带证据编号的结构化线索草稿；模型不另算数值 |
| **G5** | **F6·N6 一致性核验**：报告数字、确定性结果、披露原文三方核验 |
| F4/N4 | 确定性计算（**无 G 编号**），由 T3 代码负责 |
| T1–T9 | 巨潮取数 / PDF 抽取 / WorkflowRunner+计算 / HY4 模型 / 一手公告检索 / Agent 前端 / 极智平台 / MCP / 复用检索服务 |
| P1–P7 | 账号权限 / 免费 Token / Workflow / 知识库 / MCP 工具调用 / 技术文档 / 导师答疑 |

> v1 曾写「G1–G5（输入解析→来源→字段→计算→证据）」，本版纠正。完整对照见 `../../00-CAPABILITY-REGISTER.md` §1。

## 2. 三层架构与当前状态

| 层 | 职责 | 当前实际 | 状态 |
|---|---|---|---|
| 流程层 | N1–N7 编排、状态与门禁 | **设计有文件**（节点契约、意图决策、不变量、异常分支）；代码内无已落地 WorkflowRunner；当前编排由 CLI 子命令 + 各 Phase 脚本体现 | 设计有文件 ≠ 完整可执行（CAP-13/14） |
| 工具适配层 | 抽取/计算/检索/取数/MCP | T2/T3 已实现；T9 本地候选 CLI 已实测；T1 仅已知 URL 阶段能力；T8 未接入 | 分项见 §4 |
| 模型调用层 | N5 语义理解与证据解释 | `model_mode=none`，未接任何模型，无假调用 | ⬜（CAP-03） |

> **不把 CLI 脚本集合称为完整 Workflow**；也**不因计划使用极智平台 P3 就取消本地编排与节点状态设计**——两者是独立待办（见 `../../05-Iteration/NEXT-STEPS.md`）。

## 3. 核心链路与三处设计贡献（DESIGN_POSITION，须由实现支撑）

链路：F1 → F2 → F3 → F4 → F5 → F6 → F7（逐节点实际状态见 `../application-scenario/application-scenario-v2.md` §3）。

1. 确定性计算与模型解释分层 + 三方门禁：数字由代码算，模型最多理解/提议；导出门禁无 `skip/force`。
2. 字段级口径质检：单位/币种/期间/审计状态逐字段核对，合法单位差异不误判为报表错误。
3. 流程/工具/模型分层 + 三类任务共享骨架：不建三套流程。

> 创新主张不称行业首创；模型名、组件数量、门禁数量本身不是创新（`../../99-References/rules/COMPETITION_RUBRIC.md` J4）。

## 4. 实现状态对照表（已实现 / 阶段能力 / 未实现 分列）

| 能力 | 提交方案 | 当前实际 | 证据（包内） |
|---|---|---|---|
| PDF 本地抽取 | T2（原稿 PyMuPDF，实际自研纯 Python 解析，演进已记录） | ✅ 已实现 | `../../99-References/engineering/README.md` |
| 确定性计算 | T3 | ✅ 已实现 | 同上；`CalcSpec.md` |
| **已知 URL 下载/缓存/字节核验** | T1 的一部分 | ✅ **阶段能力**（`cli sources-fetch` + `SourceCache.fetch/verify_file`） | `../../00-CAPABILITY-REGISTER.md` CAP-07 |
| **自动公告查询与正确报告选择** | T1 | ⬜ 未实现 | CAP-08 |
| **产品入口完整取数链路** | F2 用户任务 | ⬜ 待接通 | CAP-09 |
| **本地候选检索 CLI** | T9 | ✅ 已实测（公开开发语料，3 条 `candidate`） | `../../01-RunnableAgent/run-evidence/retrieval-run.json` |
| **真实 HTTP 知识网关 / 极智平台 P4** | T9/T7 | ⬜ 未接入（`enforcement=inactive`） | CAP-11/12；`../../01-RunnableAgent/run-evidence/Phase3C.1-evidence-report.md` §六 |
| 本地 T6 工作台 | T6 | ✅ 本地可运行（任务查看/事实操作/复核/导出）；**对话入口未实现** | `../../01-RunnableAgent/run-evidence/browser_check-32of32.json` |
| 模型解释 | T4 | ⬜ 未接 | CAP-03 |
| 极智平台 Workflow/知识库/MCP | P3/P4/P5 | ⬜ 未接入；本地候选 CLI **不能**作为平台 P4 证据 | CAP-12 |
| 极智平台在线实例/前端 | T7 | ⬜ 待迁移 | CAP-12 |

## 5. 检索/知识库方案（分层标注）

- **公开开发语料 + 隔离候选索引**：`--chunks` 显式传入，不污染原库；候选 `--chunks required` 补丁**不推送**共享脚本（旧适配器不传该参数会失败）。
- **映射契约**：`corpus_manifest.json` 为 3 份公告显式登记 `source_file`，构建器与客户端共用。
- **版本化发布 + 健康绑定**：不可变 `.versions/v<ts>/` + 单一 `chunks.active.json`；健康比对当前文件哈希 + 语料身份 + 结构化回执，不继承旧成功。本轮实测：测试 fixture 曾造成活动索引漂移至 `12f61f72…`，健康正确判定 `recent_retrieval_success=false`；按设计回滚到 `v1793972197730`（`b9546603…`）后恢复 true，历史版本目录全保留（见 `../../05-Iteration/PATH-MAP.md` §5）。
- **证据链**：索引哈希 `b9546603…` 在 canonical / 活动指针 / 构建清单 / 检索回执四处一致；`../../01-RunnableAgent/run-evidence/isolated-index-chunks.json` 为包内完整副本。
- **赛事语料**：公布后另行入库、复验与切换（`../../99-References/rules/RAG_DEVELOPMENT_CORPUS.md` §5），当前未接入。

## 6. 本轮 v0.3 的验证修复（影响技术表述）

- 原文追溯改为**完整命中片段**比较（事前冻结 `strip-all-unicode-whitespace-v1` 规范化规则），不再只比前 40 字符；空片段不能通过；加入「前 40 相同、后文被篡改」反例。
- 浏览器 N3 改为**完整 64 字符摘要**比较（本次预览真实响应 + 受控报告 JSON），不再以 UI 16 字符前缀 + 长度冒充；加入「前缀相同、后半段不同」反例。
- **来源可定位 ≠ 语义支持**：完整片段能回原文不表示支持待发布的财务结论，`semantic_support=unverified`；检索结果 `support_status=candidate`。
- 原始复现/单测/浏览器新 run 记录见 `../../01-RunnableAgent/run-evidence/SNAPSHOT-MANIFEST.md`。

## 7. 平台映射（初赛固定，未改写）

N1→P3；N2→P5/T9/P4；N3→T9/P4；N4→P3 且保留 T3；N5→P1/P2+T9/P4；N6→P3；N7→P3/P4/T9。
这是**提交方案的设计映射**，不是平台已接入的证据（COMPETITION_RUBRIC J3）。

## 8. 七张架构图（包内可打开）

`../../99-References/competition/架构图1_产品全景与边界.svg` … `架构图7_异常与阻断分支.svg`（另存 PNG 同名版本）。

## 9. 待确认

- 极智平台 P3 Workflow 节点定义格式与迁移方式（需平台权限后核实）。
- 模型接入后 N5 提示词与证据绑定格式（属内部可准备事项，见 `../../02-TechnicalConfig/prompts/README.md`）。

# 功能实现（复赛版 v2 · v0.3 事实校准）

> **状态**：内部草稿，非提交就绪。v1 保留不覆盖。
> **修订依据**：① v1 把 A1 关联 F1–F7 并标「已完成」，范围写大；② A2 写成含「对话」的本地工作台；③ 在线取数全写「没有」，漏记 `sources-fetch`；④ 未把「不依赖外部条件即可准备」的内部事项单列；⑤ 跨目录引用断链。
> **状态单一来源**：`../../00-CAPABILITY-REGISTER.md`（CAP 表）。

## 0. 统一表述（用户指定口径）

> **已完成列明范围内的本地样例抽取、计算、复核与导出机制；完整 F1–F7 链路仍有缺口。本地 T6 已具备任务查看、事实操作、复核和导出界面，对话入口未实现。**

工程版本 `0.4.1-phase3b1` + 3C.1 + v0.3 修复；**零运行时依赖**（仅 Python 3.13 标准库，PDF 解析/字体映射/表格还原自写）。

## 1. 已实现功能（有可复现证据）

| 功能 | 对应节点 | CAP | 证据（包内） |
|---|---|---|---|
| 本地 PDF 抽取 → 落库 → 计算 → 待复核草稿 | F2/F3, N2/N3 | CAP-01 | `../../99-References/engineering/README.md` |
| 确定性计算（原始值/推导值分层、CalcSpec 可追溯） | F4, N4, T3 | CAP-01 | `../../99-References/engineering/docs/CalcSpec.md` |
| 事实修订（只追加不覆盖）、任务隔离、事务 | G 系列 | CAP-01 | 工程 README |
| 三方核验与证据链（引用可定位） | F6, N6, G5 | CAP-16 | `../../99-References/engineering/docs/Invariants.md` |
| 人工逐条确认/修改/驳回（追加修订） | F7, N7 | CAP-01 | CLI `fact-*` |
| 预览-提交两段式导出 + 发布资格隔离 | F7 | CAP-01 | CLI `preview/export` |
| **本地 T6 工作台**：任务查看、事实操作、复核、导出、历史产物 | T6 | CAP-05 | `../../01-RunnableAgent/run-evidence/browser_check-32of32.json`（32/32） |
| **已知公告 URL** 受控下载、缓存、PDF 验证、实际字节 SHA-256 核验、历史版本回读 | F2/N2 部分 | CAP-07 | `cli sources-fetch`、`sources.py::fetch/verify_file`（源码路径见 CAP 表） |
| **候选检索闭环**：公开语料 → 隔离索引 → 真实子进程检索 → 共用客户端校验 → 来源定位 | N3, T9 | CAP-10 | `../../01-RunnableAgent/run-evidence/retrieval-run.json` |
| 版本化发布 + 健康绑定同版本 + 可回滚 | N3 | CAP-10 | `../../01-RunnableAgent/run-evidence/v03-index-rollback.txt` |
| 完整片段追溯 / 完整摘要核对（v0.3 修复） | F6/N6、取证 | CAP-16/17 | `../../01-RunnableAgent/run-evidence/SNAPSHOT-MANIFEST.md` |

## 2. 本地 T6 工作台的实际界面（逐项核对页面区域）

页面区域：任务列表、导入样例、入口类型、能力与边界说明、事实表、计算与结论表、**导入·复核·导出**面板、来源与语料（只读）、「这个工作台做了什么、没做什么」。

- 已具备：**任务查看、事实操作、结论复核、预览、导出、历史产物列表**。
- **未实现**：自然语言对话区、公司代码+报告期自由输入、联网取数、RAG、极智平台、公网发布、多租户。产品页面自身明确标注「没有接任何模型：页面上没有自然语言理解，也没有解释生成」。
- 复核事件在**演练工作区**由脚本驱动；产物资格标 `drill`，称**演练核验样例**，不构成真实人工验收。

## 3. 三处必须分开记的取数能力（用户复核点 2）

| 层次 | 状态 | 说明 |
|---|---|---|
| 已知公告 URL 下载、缓存、字节核验 | ✅ **阶段能力** | `sources-fetch` + `SourceCache`；本轮只读核查代码存在，**未独立联网复跑** |
| 自动公告查询与正确报告选择（T1） | ⬜ 未实现 | 按公司/报告期自动查找正确公告 |
| 产品入口中的完整取数链路 | ⬜ 待接通 | 上述能力接入用户任务 F2 |

> 不能笼统写「在线取数没有」，也不能把已知 URL 下载写成「T1 已完成」。

## 4. 明确未实现（⬜，勿混进「已完成」）

| 功能 | 节点 | CAP |
|---|---|---|
| 完整 F1–F7 产品链路（缺 F5、在线取数、对话入口、平台前端） | F1–F7 | CAP-04 |
| 真实模型解释（HY4/TokenHub） | F5/N5/G4, T4 | CAP-03 |
| 自然语言对话入口 | T6 | CAP-06 |
| 自动公告查询（T1） | F2/N2 | CAP-08 |
| 产品入口完整取数链路 | F2 | CAP-09 |
| 真实 HTTP 知识网关 / 权限隔离实测 | T9 | CAP-11 |
| 极智平台实例、Workflow、知识库、MCP（T7/T8/P3–P5） | — | CAP-12 |
| 本地 WorkflowRunner 代码落地 | T3 | CAP-14 |
| invest_research / wealth_edu 两类任务 | 复赛扩展 | CAP 表 §1 定位 |
| 真实人工独立验收 | F7 | CAP-17 |

## 5. 「不依赖外部条件」的内部可准备事项（用户复核点 2）

以下**没有模型 KEY、没有平台权限也能做**，不得统称「等外部条件」：

- N1–N7 编排设计、节点 JSON 契约与节点级测试（CAP-13/14）。
- **N5 产品提示词草稿、输入输出 schema、证据驱动解释的验证样本**（CAP-15）。
- 当前 T6 与计划对话入口的差距清单（CAP-05/06）。
- 现有 `sources-fetch` 下载能力与候选检索如何接入用户任务（CAP-07/09/10）。
- 完整片段追溯与语义支持判定的分离规则（CAP-16，本轮已落地比较器）。

最小实施顺序见 `../../05-Iteration/NEXT-STEPS.md`；本轮**不自动开展**这些新功能。

## 6. CLI 子命令清单（真实入口）

`probe / smoke / manifest / initdb / extract / tasks / facts / fact-confirm / fact-revise / fact-reject / recalc / claims / review / preview / export / serve / reports / sources-fetch / sources-list / source-register / corpus-build / corpus-verify / corpus-health / corpus-retrieve`

> CLI 是**开发与自检阶段入口**，不等于最终产品界面完成；CLI 子命令集合也不等于完整 Workflow。

## 7. 关键工程不变量

- 模型不算数：计算、状态、约束、证据关联由确定性代码负责。
- 事实不可改，只能新增修订（旧版永久保留）。
- 导出门禁无 `skip/allow_*/force` 参数。
- 发布与健康绑定同一版本；检索回执不继承旧成功。
- 完整片段可回原文只证明**来源可定位**，不证明语义支持（R11）。

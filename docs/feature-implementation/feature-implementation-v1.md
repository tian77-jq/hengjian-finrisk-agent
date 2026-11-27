# 功能实现（复赛版 v1 草稿）

> 状态：🟡 草稿待评审确认。原则：已实现/未实现**分表**，每项附真实证据路径。

## 1. 已实现功能（有可复现证据）

工程版本 `0.4.1-phase3b1`（schema v4），**零运行时依赖**（仅 Python 3.13 标准库；PDF 解析/字体映射/表格还原全部自写）。

| 功能 | 对应节点 | 证据 |
|---|---|---|
| 本地 PDF 抽取 → 落库 → 计算 → 待复核草稿 | F2/F3, N2/N3 | `cli extract`；Phase 2A |
| 确定性计算（原始值/推导值分层、CalcSpec 可追溯） | F4, N4, T3 | `src/finrisk/calc/`；`cli recalc/claims` |
| 事实修订（不可改只追加）、任务隔离、事务 | G 系列 | `store/`、`tx/`；Phase 1 |
| 三方核验与证据链（引用可定位） | F6, N6 | `gates.py`；`Invariants.md` |
| 人工逐条确认/修改/驳回（追加修订不覆盖） | F7, N7 | `cli fact-confirm/fact-revise/fact-reject` |
| 预览-提交两段式导出 + 发布资格隔离 | F7 | `cli preview/export`；Phase 2B/3A |
| 本地 T6 工作台（任务入口/结果区/复核导出，回环监听） | T6 | `cli serve`；`src/finrisk/web/server.py` |
| 候选检索闭环（公开语料 → 隔离索引 → 真实检索 → 客户端校验 → 来源定位） | N3, T9, P4 | `cli corpus-build/verify/health/retrieve`；`run-evidence/retrieval-run.json` |
| 版本化发布 + 健康绑定同版本 | N3 | `.versions/` + `chunks.active.json`；`chain-build-retrieve-health.log` |

## 2. CLI 子命令清单（真实入口，`src/finrisk/cli.py`）

`probe / smoke / manifest / initdb / extract / tasks / facts / fact-confirm / fact-revise / fact-reject / recalc / claims / review / preview / export / serve / reports / sources-fetch / sources-list / source-register / corpus-build / corpus-verify / corpus-health / corpus-retrieve`

## 3. 未实现（⬜，勿混入"已完成"）

| 功能 | 说明 | 节点 |
|---|---|---|
| 真实模型解释 | `model_mode=none`；意图决策层契约已定但默认关闭 | F5/N5, T4 |
| 在线公告取数 | 仅本地样例导入（3 份真实公告已入 `var/sources`，字节一致已核） | F2/N2, T1 |
| 极智平台在线实例/前端 | 待迁移 T7 | T6/T7 |
| MCP 工具适配 | 未接入 | T8/P5 |
| invest_research / wealth_edu | 复赛扩展，未实现（提交方案即如此定位） | G 系列 |

## 4. 关键工程不变量（卖点，均有实现与测试）

- 模型不算数：计算、状态、约束、证据关联由确定性代码负责。
- 事实不可改，只能新增修订（旧版永久保留）。
- 导出门禁函数无 `skip/allow_*/force` 参数，调用方无法放宽。
- 发布与健康绑定同一版本；检索回执不继承旧成功。

## 5. 待确认项

- 三类任务中②③是否在复赛期实现部分能力（需用户决策与排期）。

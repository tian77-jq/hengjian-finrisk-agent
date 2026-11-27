# Phase 2B：人工复核与正式导出闭环

> 范围：`D:\Financial Agent\dev\finrisk\`。样例 PDF 只读，不联网，不接模型，不做前端。
> 结论口径见文末「可声称 / 不可声称」。

**可以说的：** 本地样例抽取后的人工复核与正式导出闭环，在本文列明的范围内完成验证。
**不能说的：** 完整 Financial Agent 已完成；真实模型已验证；通用财报抽取准确率已证明；
仅因所有测试通过，财务结论就必然正确。

---

## 1. 本轮要解决的六类旧错

Phase 2B 的目标不是"再加一个导出按钮"，而是掐掉六类反复出现的失败形态
（对应 `DEVELOPMENT_ACCEPTANCE_RULES.md` 的 R01–R24）：

| 旧错形态 | 本轮对应风险 | 责任层 | 入口约束 | 回归证据 |
|---|---|---|---|---|
| 数据保存成功，但业务事实已错 | 抽取/适配层自造"已完成" | 适配层如实转述内核状态 | `recalc`/`extract` 只报内核 status | `test_gap2`、`test_n` |
| 门禁函数存在却没接进入口 | `export` 绕过 `publish_reasons` | `report.plan/prepare/commit` 单一实现 | 导出时重跑门禁，无 bypass 参数 | `test_a`、`test_o` |
| 正文/状态/面板/导出各用一份结果 | 状态四份副本互不一致 | `report.plan()` 为唯一口径 | 快照 `digest` 绑定纳入集合 | `test_i`、`test_p` |
| 用户只改一处却连带改变未授权字段 | 人工改值波及无关指标 | `deps.invalidate` 有向图 | 只标受影响项 | `test_d`、`test_e` |
| 旧结果/旧复核在数据变化后继续生效 | 接受过的结论"自动复活" | 失效传播 + 复核 `stale` | 重算不恢复复核 | `test_d`、`test_f` |
| 脚本测试/规则判断/人工兜底被写成成绩 | `rule:phase2a` 冒充人工复核 | `review.source` 三分 + `PUBLISH_REVIEW_SOURCES` | 只有 human/test 放行 | `test_gap1`、`test_review_source_is_explicit_and_limited` |

R 编号逐项对照（重点项）：

| R | 要求 | 本轮落地 | 证据 |
|---|---|---|---|
| R01 | 模型决断、代码守界 | 计算/门禁/事务全在代码；模型位留空（`model_mode=none`） | `IntentDecision.md` §2 |
| R02 | 先定读写范围，记录/咨询/假设不升级为执行 | `--source`、`--kind assumption`、能力闭集 | `test_c2`、`test_write_kinds_...` |
| R03 | 混合任务逐项完成，输出不覆盖底稿 | `mixed` 不转写操作；导出按指标逐条纳入/排除 | `IntentDecision.md` §9.3、`test_o` |
| R04 | 事实事件保留角色、来源、确定性与更正关系 | `origin` + `confirmation` + `review.source` + `revision_no` | `test_c`、schema v3 |
| R06 | 条件/采用/满足三次验证 | 事实可用性 → 计算 → 发布判定分三步 | `gates.py`、`test_f` |
| R07 | 局部修改只影响目标与必要依赖 | 失效传播只标受影响计算/结论/复核 | `test_d`、`test_e` |
| R08 | 批量原子提交、定向撤销、未知结果各有语义 | 单事务 + `idem_key` 重放 + `VersionConflict` | `test_j`、`test_i` |
| R09 | 单一有效快照涵盖正文/证据/列表/统计/导出 | `report_snapshot` + `current_status()` | `test_p`、`finrisk reports` |
| R10 | 检索按问题选上下文，按断言选证据等级 | 报告只列本结论引用的证据 | `test_o`（证据索引） |
| R11 | 来源可定位、数值可比、支持与复核分开报告 | 报告分「结论/排除/计算/能力限制」四节 | `docs/samples/` |
| R12 | "已完成"必须有可回读回执 | 每个写命令输出 `revision_no`/`review_id`/`snapshot_id` | 全部 CLI 用例 |
| R15 | 修复版本、测试对象、入口、产物形成版本链 | `build_manifest.json` + `parser_version=2b-1` + 快照版本 | §9 |
| R16 | 测试真值独立，标准答案不进运行时 | 断言值只在 `tests/`；命令不读 `tests/fixtures` | 全部用例 |
| R17 | 每条规则要有正例、反例与组合 | 每条不变量都配反例（如 `test_c` vs `test_g`） | `TestPlan.md` |
| R18 | 首跑/重试/修复后可追踪 | `audit` 表 + `seq` + `idem_key` | `test_j`、`test_l` |
| R19 | 产品结论、执行完整性、测试合规分开 | 报告分「结论」与「能力限制」；测试事件标注来源 | `test_review_source...` |
| R20 | 先定任务真值，再分理解/正确/完整/体验 | 意图层对照协议分「判断」与「任务」两维 | `IntentDecision.md` §9.5 |
| R24 | 首错定位到责任层，修复保留能力并锁定回归 | 五类缺口各有一条回归用例长期锁定 | §4 |

---

## 2. 设计差异：把"规则确认"和"人工复核"彻底拆开

五件事从此**不能互相顶替**：

| # | 动作 | 谁做 | 产出 | 不能替代什么 |
|---|---|---|---|---|
| 1 | 字段规则确认 | `extract` | `confirmed_rule` | 不能产生复核事件 |
| 2 | 人工核对字段 | 人（`fact-confirm/revise/reject`） | 新修订或状态变更 + 审计 | 不能直接放行结论 |
| 3 | 结论结构/数值/证据检查 | `claims`（只读） | 门禁原因清单 | 不等于人已接受 |
| 4 | 人工接受/存疑/驳回 | 人（`review`） | `review` 事件（带 `source`） | 不能自动生成 |
| 5 | 导出草稿 / 正式报告 | `export` | 快照 + 产物 | 草稿不能当正式 |

关键实现点：

- `ReviewSource ∈ {human, test, rule, system, unknown}`；`PUBLISH_REVIEW_SOURCES = ("human", "test")`。
  v2→v3 迁移把历史 `rule:phase2a` 回填为 `rule`，**保留审计但不放行**。
- `extract` 只写 `prepare/commit` 草稿，输出里固定 `review_events_created: 0`。
- `review` 必须携带 `--expect-version` 与 `--expect-basis`；事务内重新校验，变了就 `VersionConflict` / `BasisConflict`。
- `reviewer` 只是审计标签（报告里写明"未做身份认证"）。

## 3. 状态传播与"重复抽取不覆盖人工决定"

`recalc`/`extract` 的适配层只做转述：`CalcOutcome.status` 取 `calc.status.value`
（`applied/blocked/not_supported/skipped/failed`），程序异常单列 `status="error"` + `error_class`；
`publishable = calc.publishable and status not in _NON_APPLIED`。

重复抽取的合并规则（`extract/persist.py`）：

| 现状 | 处理 | `decision` |
|---|---|---|
| 没有修订 | 新建 r1 | `created` |
| 同值同证据且 ACTIVE | 复用，**确认状态原样保留** | `reused` |
| 上次被人工拒绝 | 不复活，记候选 | `kept` |
| 人工确认/纠正/覆盖过 | 不静默覆盖，记候选 | `kept` |
| 其余且值不同 | 追加修订并触发失效 | `created` |

"重算""重新抽取""复核"是三个独立动作：重算只读当前有效事实，不复用旧复核，
也不写任何复核事件（`review_state_hint` 在输出里明说）。

## 4. 五类缺口：失败复现 → 修复 → 回归

复现记录：`docs/phase2b_gap_probe_before.txt`（修复前，真实入口/被测规则原文跑出来的）。

| # | 修复前（实测） | 修复后 | 回归用例 |
|---|---|---|---|
| 1 | `review` 表 1 行 `reviewer='rule:phase2a' decision='accept'`；`export.allowed=True included=1` | 抽取后复核事件 0 条，正式报告纳入 0 条 | `test_gap1_extract_creates_no_review_event` |
| 2 | 内核 `blocked（reason=consistency）` → 适配层记 `applied`，结论引用该 blocked 计算 | `status=blocked`、`publishable=False`，不生成结论 | `test_gap2_blocked_calc_keeps_internal_status` |
| 3 | 人工确认 `confirmed_human (r1)` → 重抽后 `confirmed_rule (r2)` | 保持 `confirmed_human (r1)`，不追加修订 | `test_gap3_reextract_keeps_confirmed_human` |
| 4 | `[FAIL] 单季值不等于累计值：215653 vs 215653` | 该判定项不存在；只看期间/列/位置 | `test_single_quarter_equal_to_ytd_is_not_an_error`（规则层）+ `test_gap4_cli_has_no_value_inequality_requirement` |
| 5 | `[PASS] 营业收入本年累计跨表一致：215,653@p[12]`（仅一处） | 两处以上才叫跨表一致；一处写"未取得第二处可比披露，不构成跨表核验" | `test_single_page_disclosure_is_not_cross_table_pass`（规则层）+ `test_gap5_cross_table_claim_needs_two_participating_places` |

> 诚实说明：缺口 4、5 在**真实样例上不复现**——样例里单季值与累计值本来就不相等，
> 营业收入也确实有两处披露（p2 主要会计数据、p12 利润表）。修复前的复现是直接调用被测规则、
> 只喂 p12 一张表得到的。因此这两条的回归放在抽取层规则测试，CLI 层只做正向对照。

另外修正的两处"样例特征变业务约束"：

- 抽取层不再自带同比公式与 `0.02` 常量：`verify.disclosure_checks` 复用 `calc.specs.half_unit`，
  资产增幅披露值（原文 5.97）按同一精度规范比较；缺披露时写"本条未覆盖（不以重算成功冒充已核验）"。
- `assets_yoy_disclosed` 从原文定位，不硬编码 5.97。

## 5. 人工入口的最小操作集（全部是 CLI）

| 动作 | 命令 | 关键约束 |
|---|---|---|
| 列任务 | `tasks` | 显示版本、复核事件数与来源分布 |
| 查看事实 | `facts` | 只读；带证据页码/原文/候选/假设 |
| 确认事实 | `fact-confirm --revision --expect-version` | 只改确认状态，不动原文 |
| 修改事实 | `fact-revise --kind {correction,assumption,override}` | 追加修订；`assumption` 不进计算 |
| 拒绝事实 | `fact-reject --reason` | 保留修订与理由，下游失效 |
| 重算 | `recalc` | 逐规格报成功/阻断/缺失/不适用 |
| 查看结论 | `claims --claim` | 结论/计算/输入修订/证据/依据摘要 |
| 复核 | `review --decision --expect-version --expect-basis --source` | 事务内校验版本与依据 |
| 导出 | `export --kind {draft,formal}` / `--prepare-only` / `--commit-snapshot` | 两阶段；冲突退出码 5 |
| 查历史产物 | `reports` | 标 `current/invalidated/conflict` |

CLI 不实现第二套计算/状态/门禁：全部调用 `Workspace` / `report` / `gates`。

## 6. 人工改值 ≠ 改写原文

- `correction`：值仍应忠于已定位原文；原文里找不到同值数字 → 自动打 `raw_mismatch`；
- `assumption`：写 `assumption` 表，不覆盖披露事实，不参与正式计算与导出；
- `override`：标 `MANUAL_OVERRIDE` + `raw_mismatch`，不能作为"原文已验证值"。

`publish_reasons` 因此新增三条拒绝：`review.source` 不合资格、`MANUAL_OVERRIDE`、
`raw_mismatch`。示例（演练产物）：把 74,262 改成 90,000 后，原文仍是 `74,262`，
`flags=['raw_mismatch']`，该链上的结论在正式报告里被明确排除。

## 7. 结论原子化

`Metric(metric_code, spec_code, name, fact_codes, emphasis)` 一条指标一条结论：

| metric | 规格 | 说明 |
|---|---|---|
| `M-OCF-PROFIT` | SPEC-001 | "经营活动现金流量净额 / 归属于母公司股东的净利润"，观察性指标 |
| `M-ASSET-GROWTH` | SPEC-003 | 重算值，是否与披露增幅一致见核对项 |
| `M-REVENUE-YOY` | SPEC-004 | 上年同期取直接披露值；反算值标为估算 |

`build_claims` 只用 `publishable` 的计算；同 metric 的旧结论被新结论 `superseded`。
反算值（SPEC-005）只作精度检查，不替代直接披露值。

## 8. 正式报告由发布快照生成

`plan()` → `prepare()` → `commit()`；`commit` 先渲染临时文件，再重算 `plan()` 比对
`digest` 与 `task_version`，不一致就 `status=conflict` + 退出码 5，不落文件。
同名不同内容自动换名，不覆盖历史产物。`current_status()` 按**当前**门禁重判历史快照。

产物含：`task_id`、文档 `sha256`、快照 `snapshot_id`、`digest`、任务版本、纳入/排除、
每条结论输入修订与证据位置、适用复核事件（含 `source`）、生成时间、能力限制。

## 9. 验证命令与结果（本机实测）

```
.venv/Scripts/python.exe -m pytest          # 271 passed（本机 80–84 秒）
.venv/Scripts/python.exe -m finrisk.cli smoke
                                            # 13/13 通过（自检，不含真实人工复核）
.venv/Scripts/python.exe tools/phase2b_drill.py --out docs/samples
                                            # 隔离库演练，产物见 docs/samples/
```

测试构成（实际收集数，不是沿用旧数）：

| 层 | 数量 | 说明 |
|---|---|---|
| 既有 Phase 1 / 1.1 / 2A | 215 | 未删减；仅按规格变更同步断言 |
| `tests/cli`（本轮新增） | 25 | 8 条缺口回归 + 17 条 A–P 场景，全部子进程调用 CLI |
| `tests/regression/test_phase2b_extract_rules.py` | 6 | 缺口 4/5 的规则层回归 |
| `tests/unit/test_intent_contract.py` | 25 | 意图契约边界（不接模型） |
| 合计 | **271** | |

## 10. 隔离库演练（`tools/phase2b_drill.py`）

从**空的临时库**开始，只用 CLI：

1. `extract` → 11 字段全 ok，6 个规格全 `applied`，3 条结论全待复核，复核事件 0 条；
2. `facts` → 每条带证据页码与原文片段；
3. `fact-confirm` 1 条、`fact-revise` 1 条（改成原文没有的 90,000）、`fact-reject` 1 条；
4. `recalc` → 6 个规格仍 `applied`，提示"重算成功不等于复核通过"；
5. `review` → 只对"仅缺复核"的结论接受，带 `raw_mismatch` 的拒绝接受；
6. `export --kind draft` → 纳入 3 条、排除 1 条（被替代的旧结论）；
7. `export --kind formal` → 纳入 1 条、排除 3 条，复核来源 `['test']`；
8. `reports` → 两份历史草稿标 `invalidated` 并给出原因，正式快照 `current`。

样例产物（`docs/samples/`）：

- `sample_draft-*.md` / `.json`：含待复核与排除项的诊断草稿；
- `sample_formal-*.md` / `.json`：只含通过门禁的 1 条结论 + 排除项原因 + 证据索引 + 能力限制。

## 11. 哪些操作由规则 / 测试 / 真实人工触发

| 触发者 | 动作 | 证据 |
|---|---|---|
| 规则 | 抽取、规则确认（`confirmed_rule`）、6 个计算、门禁判定、失效传播 | `extract` 输出、`docs/phase2b_gap_probe_before.txt` |
| 测试（脚本，`source=test`） | A–P 与演练中的 confirm/revise/reject/review | 报告里标"含测试事件，**不构成真实人工验收**" |
| 真实人工 | 无。本轮**没有**一次真实人工复核 | 因此不声称"人工复核已验收" |

## 12. 未实现 / 未验证（不要当成已有能力）

- 无真实人工复核记录：所有复核事件来自测试或演练脚本；
- 无模型：`model_mode = none`；意图层只有 `DisabledDecider`；
- PDF 只支持有文本层、非加密、非对象流的单份季报；扫描件/OCR/多版式未覆盖；
- 支持范围仅 601328 这一份样例；**没有**通用准确率结论；
- 单用户本地库，无并发写、无多租户、无权限与身份认证；
- `M-OCF-PROFIT` 等只是算术比，不构成舞弊或行业判断；
- 未接 HY4、未开 RAG、未联网、未发布。

## 13. 构建清单与下一阶段最小范围

- `build_manifest.json`：`python -m finrisk.cli manifest` 重新生成（含 `source_hash` / `docs_hash`）；
- schema `v3`（非破坏迁移：`review.source`、`claim.metric_code`、`report_snapshot`、
  `fact_candidate`、`assumption`）。

下一阶段最小范围（建议，不含模型）：

1. 换第二份、结构不同的季报，只补"抽不到时如何报缺口"，不扩解析器；
2. 把 `review` 的 `expected_basis` 冲突做成可重试的两步确认（先刷新视图再决定）；
3. 意图层只在拿到授权后做对照验证，仍保持 `executable=False`。

---

相关文档：[`IntentDecision.md`](IntentDecision.md)（意图契约）、[`Invariants.md`](Invariants.md)、
[`Transaction.md`](Transaction.md)、[`DomainModel.md`](DomainModel.md)、[`TestPlan.md`](TestPlan.md)。

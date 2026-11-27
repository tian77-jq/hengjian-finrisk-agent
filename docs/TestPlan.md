# TestPlan.md（Phase 1 修订版）

> 22 条用例保留为**固定编号**，但每条必须给出：输入夹具、预期状态/错误码、自动化断言位置。
> 本轮只覆盖"领域 + 存储 + 计算 + 事务"能证明的部分；抽取/模型/入口相关的用例**明确标未覆盖**，
> 不用"删用例"或"改预期"来取得通过。

---

## 1. 七类测试：能证明什么，不能证明什么

| 类型 | 做法 | 能证明 | **不能证明** |
|---|---|---|---|
| 单元 UT | 纯函数直接调用 | 单个判定在该输入下行为正确 | 链路正确、真实文档可解析 |
| 属性 PT | hypothesis 生成输入 | **实际生成范围内**未发现违规 | 所有输入永远正确（生成器覆盖不到的空间未知） |
| 组合 CT | 固定夹具 + 断言状态与错误码 | 已枚举的风险点被覆盖 | 未枚举的失败模式 |
| 对抗 ADV | 注入错误主体/伪造数字/部分证据 | 防线在该攻击下不退让 | 真实用户的创造性错误 |
| 回放 RPL | 固定样本重放，比对状态与结果 | 版本间不回归 | 新样本上仍正确 |
| 集成 IT | 临时库 + 临时文件区 + 故障注入 | 存储/事务/恢复在该故障下可检测可补偿 | 生产级并发与断电安全 |
| 端到端 E2E | 从**最终实际入口**跑通 | 该路径与样本成立 | 入口与源码全部等价（需版本探针另行核对） |

**样例边界**：交通银行 2026Q3 是首个闭环样本。在加入"不同布局且未针对其结果调试过"的独立样本之前，
**只报告样例覆盖范围**，不宣称自动抽取通用性。

---

## 2. 22 条用例：夹具、断言、Phase 1 覆盖状态

| 编号 | 用例 | 夹具/输入 | 关键断言 | Phase 1 |
|---|---|---|---|---|
| CT-01 | 正常单份报告闭环 | `fixtures/sample_601328_2026q3.json`（人工核对冻结值） | 事实可建、计算 `applied`、复核后可导出 | **部分**（无 PDF 抽取、无导出产物） |
| CT-02 | 同名/简称歧义/代码不匹配 | 任务创建参数 | `AmbiguousIssuer` / `ListingMismatch` | **部分**（仅 `ListingMismatch`） |
| CT-03 | 单季 vs 前三季累计混用 | EPS 0.79(YTD) 与 0.27(Q3) | `period_type` 不同 → `incomparable`，不比较 | 已覆盖 |
| CT-04 | 同比/环比/较年初混用 | `growth_recalc` 传 `comparison=same_period_last_year` 与 `vs_year_begin` | 错配 → 拒绝 | 已覆盖 |
| CT-05 | 合并/母公司/调整前后 | 第 9 页 16,476,080（合并）与 15,442,860（母公司） | `entity/basis` 不同 → `EntityMismatch` | 已覆盖 |
| CT-06 | 单位换算 百万/万/元/元每股/%/pp | `(215653, CNY_MM)` ↔ `CNY` | 换算往返相等；`%` 与 `pp` 不可加 | 已覆盖 |
| CT-07 | 合法多单位共存 | 主表 `CNY_MM` + EPS `CNY_PER_SHARE` | **判合法**，不得报错 | 已覆盖 |
| CT-08 | 零分母/负基数/缺失/不可比 | 0 / -100 / None / 期间不符 | 分别返回 4 种 reason，绝不产出增长率 | 已覆盖 |
| CT-09 | 跨页/表格错位/抽取失败/不支持格式 | `73 310 ,`、`10 61 .`、`1 2 3 4` | 前两者 `repaired=True` + 需确认；第三者 `AmbiguousNumber` | 已覆盖（解析层） |
| CT-10 | 反算上期 vs 真实上期披露 | 199,641.73 vs 199,645 | 前者 `derived_from_calc` 非空、标"估算"；后者为 `disclosure` | 已覆盖 |
| CT-11 | 更正/否定/假设/指代/只改一字段 | Patch 序列 | 假设不覆盖正式任务；越界改动回滚 | 已覆盖（Patch 层） |
| CT-12 | 多公司/多任务隔离 | 两个 task 同 field_code | 互不可见；跨 task 读抛错 | 已覆盖 |
| CT-13 | 来源属错误主体 | 母公司数值当合并用 | `EntityMismatch` | 已覆盖 |
| CT-14 | 引用存在但不支持结论 | claim 引用无关页码 | `support_review` 8 维中标 `value/field` 不支持 | 已覆盖（结构化核对） |
| CT-15 | 仅部分断言有证据 | 3 条 claim，1 条无证据 | 2 条可发布、1 条阻断；不整篇拒绝 | 已覆盖 |
| CT-16 | 四视图一致 | 同一快照渲染表格与正文 | 语义值/单位/币种/期间/舍入/版本相同；**不要求字节一致** | 已覆盖（2 个内置视图） |
| CT-17 | 复核后数据改变 | 复核 → 新修订 | 旧复核 `stale`，导出被拒 | 已覆盖 |
| CT-18 | 重复请求/版本冲突/部分失败/未知结果 | 幂等三态 + 故障注入 | 同键同载荷复用、同键异载荷冲突、无部分成功 | 已覆盖 |
| CT-19 | 无语料/空召回/服务未起/鉴权失败/额度不足 | 状态枚举 | 分别落到不同 `status`，`not_invoked` 不计成绩 | **未覆盖**（Phase 3，RAG/模型未接） |
| CT-20 | 断路器半开/重启恢复 | 文件提交中断 + 进程重开 | `prepared→published` 可恢复；`missing`/`orphan` 可识别 | **部分**（文件恢复已覆盖；断路器未实现） |
| CT-21 | 提示注入改变工具权限 | 文本含指令 | 数值引用扫描不因文本改变权限 | **未覆盖**（Phase 3） |
| CT-22 | 从最终实际入口重跑导出 | 构建清单 + 运行时探针 | 探针输出 `source_hash / build_hash / model_mode` | **部分**（探针已实现，产品入口 Phase 4） |

> 覆盖状态词义：**已覆盖** = 有自动化断言并通过；**部分** = 只覆盖了其中一层；**未覆盖** = 本阶段不具备条件。

---

## 3. 属性测试的边界（写进测试注释）

- 属性断言只写"守恒/幂等/隔离/单调/可逆"这类**结构性**性质，不写"业务正确"。
- 每个属性测试在 docstring 里写明：`proves: 在 hypothesis 生成范围内无违规；does not prove: 全空间正确`。
- 字符串快照只用于表达回归，**不作为财务正确性证据**。

---

## 4. 版本验收（替代"入口哈希 = 源码哈希"）

```
构建清单 build_manifest.json：
  source_hash   —— src/ + tools/ + tests/ 全部文件内容哈希（按相对路径排序后拼接再哈希）
  docs_hash     —— docs/ 全部文件内容哈希（文档变了也应该看得出来）
  build_hash    —— 构建产物哈希（Phase 1 无编译产物，等于 source_hash 并标注 reason）
  config_hash   —— 影响结果的全部常量：decimal_prec=28、ROUND_HALF_UP、
                   schema 版本、文件区布局 v1（Phase 1 无配置文件，故以此代替）
  model_mode    —— none | stub | real（Phase 1 恒为 none）
  prompt_version—— none（Phase 1 未接模型）
  entry         —— 实际入口标识（Phase 1：python -m finrisk.cli）
运行时探针：
  python -m finrisk.cli probe → 打印上述字段 + 运行解释器版本 + 库版本
```

验收判据：探针输出的 `source_hash` / `docs_hash` / `config_hash` 与本次构建记录一致；
**不要求**"入口哈希字面等于源码哈希"。

---

## 5. 测试目录

Phase 1 交付时实测：**152 个用例**（unit 79 / case 40 / integration 28 / property 5）。
Phase 1.1 + Phase 2A 之后实测：**215 个用例，全部通过**（见 §6 的增量映射）。

```
tests/
  unit/        test_numfmt, test_ids, test_tolerance, test_engine, test_fact_model, test_build
  case/        test_patch, test_isolation, test_gates, test_views, test_numrefs
  integration/ test_store, test_files, test_cancel, test_sample_601328
  property/    test_properties（5 条结构性质，每条注明 proves / does not prove）
  regression/  Phase 1.1 定向修复（44 条）+ Phase 2A 抽取闭环（17 条）
  fixtures/    sample_601328_2026q3.json（人工核对冻结值，带页码与列头）
```

内部 CLI 也有一个端到端自检：`python -m finrisk.cli smoke` 用同一份夹具把
"事实 → 计算 → 主张 → 复核 → 导出判定"跑一遍，13 项检查全过才返回 0（有对应测试覆盖）。

---

## 6. Phase 1.1 / 2A 增量映射

### 6.1 Phase 1.1（44 条，全部从服务入口触发）

| 文件 | 条数 | 证明什么 |
|---|---|---|
| `regression/test_phase11_calc_entry.py` | 12 | 计算入口只吃引用；未确认/无证据/派生值/歧义进不了计算；假值造不出结果 |
| `regression/test_phase11_invalidation.py` | 6 | 事实改版/确认/否定 → 计算失效 → 线索 stale，含 A→B 两级传递 |
| `regression/test_phase11_review_export.py` | 12 | 复核可追加、序号稳定、"曾 accept"不算通过、`can_publish` 与 `export_gate` 同一判定 |
| `regression/test_phase11_document.py` | 5 | 跨任务文档身份不冲突；同任务重复导入复用；`reimport` 新增 variant |
| `regression/test_phase11_snapshot.py` | 3 | 计算输入回读口径完整；v1→v2 迁移后旧行标 `legacy_incomplete`，不填哨兵 |
| `regression/test_phase11_patch_identity.py` | 6 | 请求身份/业务对象/内容摘要三分；`expected_version` 是令牌不是内容 |

### 6.2 Phase 2A（17 条，真实 PDF，只读）

| 用例 | 证明什么 | 不能证明什么 |
|---|---|---|
| `test_extracts_nine_core_inputs_plus_eps` | 九项核心输入 + 每股收益十项全部抽到且与披露一致 | 不外推到其他公司/其他版式 |
| `test_every_field_has_traceable_provenance` | 每项都带 页/行标签/列标题/原始行 文本 | 不证明"看到的就是人眼看到的渲染效果" |
| `test_periods_come_from_table_headers_not_from_guess` | 期间来自表头解析，不是按页码硬编码 | 不证明任意表头写法都能解析 |
| `test_quarter_and_ytd_are_not_mixed` | 单季/累计同表不同列，值不同 | 不证明同一单元格不会被误读成另一列 |
| `test_disclosed_yoy_uses_direct_prior_year_figure` | 上年同期取原文披露值（第 12 页），重算仅作精度检查 | 不证明"反算永远不可用" |
| `test_parentheses_negative_on_real_cell` | `(55,795)` → `-55795` | — |
| `test_thousands_separator_is_parsed` | `16,476,080` → `16476080` | — |
| `test_footnote_markers_do_not_leak_into_values` | 上标脚注 1/2 被单独记录，不污染数值 | 不证明所有脚注形式都识别得到 |
| `test_per_share_unit_is_a_declared_difference_not_a_conflict` | 每股收益"人民币元"是**已声明**的独立单位，不报冲突 | 不证明未声明的单位差异会被放过 |
| `test_results_are_stable_across_runs` | 两次抽取字段与检查逐字一致 | — |
| `test_reprocessing_same_pdf_is_idempotent` | 同任务重复处理不新增文档/事实/修订 | — |
| `test_two_tasks_with_same_pdf_do_not_collide` | 同 PDF 两任务文档与事实各自独立 | — |
| `test_unconfirmed_facts_block_calculation` | 未确认 → 所有计算被门禁拒绝，库里 0 条 calculation | — |
| `test_rule_confirmed_facts_pass_the_gate` | 规则确认（`confirmed_rule`）后计算通过 | 不证明"规则确认等价于人工确认" |
| `test_ambiguous_cell_keeps_gap_and_blocks_calculation` | 无法唯一还原的单元格 → 缺口 + 无值事实 + 计算被拒 | 歧义来自**指定单元格**，不是识别随机产生的 |
| `test_revising_a_fact_invalidates_calc_and_claim` | 抽取出的上游事实改版 → 计算失效 → 线索 stale → 不可导出 | — |
| `test_reopen_process_recovers_persisted_facts` | 真开子进程从库里读回，值与确认状态一致 | 不证明崩溃中断恢复（那是事务层用例） |

**关于夹具**：Phase 2A 的用例**不读** `tests/fixtures`。断言里的期望值写在测试里，
是"验收基准"；被测程序本身只从 PDF 字节里取数（`finrisk.extract` 不 import 任何 fixture 路径）。

---

## 7. Phase 2B 增量（25 + 6 + 25 = 56 条）

### 7.1 `tests/cli/`：入口级回归（25 条，全部 subprocess 调 CLI）

基座 `tests/cli/conftest.py`：一次真实抽取产出基线库（session 级），每个用例复制一份互相隔离；
`cli(*args)` 用 `python -m finrisk.cli` 子进程执行并断言退出码。
测试里模拟的人审动作一律 `--source test`，报告必须把它标成"不构成真实人工验收"。

| 用例 | 证明什么 | 不能证明什么 |
|---|---|---|
| `test_gap1_extract_creates_no_review_event` | 抽取后复核事件 0 条、3 条结论 pending、正式报告纳入 0 条 | 不证明人看过这些结论 |
| `test_gap2_blocked_calc_keeps_internal_status` | 缺输入时 SPEC-004 `blocked`、`result=None`、不生成结论 | 不证明其他规格不会被误标 |
| `test_gap3_reextract_keeps_confirmed_human` | 人工确认后重抽仍是 `confirmed_human`，不追加修订 | — |
| `test_gap4_cli_has_no_value_inequality_requirement` | 入口不再输出"单季值不等于累计值"这类判定 | 值相等的情形在规则层用例里 |
| `test_gap5_cross_table_claim_needs_two_participating_places` | "跨表一致"必须列出两处不同页码 | 单处披露在规则层用例里 |
| `test_review_source_is_explicit_and_limited` | `--source rule` 被拒（退出码 2）；`test` 事件在报告里被标注 | 不证明身份认证 |
| `test_review_requires_what_the_user_actually_saw` | 缺 `--expect-version` / `--expect-basis` 直接拒 | — |
| `test_a_extraction_leaves_claims_pending` | 抽取只产草稿；正式报告空且明说"没有任何结论通过门禁" | 不证明财报没问题 |
| `test_b_viewing_never_changes_state` | 查看事实/结论/任务不改版本、不改复核 | — |
| `test_c_confirm_revise_reject_keep_original_text` | 确认/改值/拒绝都能回读；原文与 r1 保留；改值带 `raw_mismatch` | 不证明截图级渲染 |
| `test_c2_assumption_does_not_touch_disclosure_fact` | 假设不覆盖事实、重算结果与假设前完全一致 | — |
| `test_d_change_invalidates_dependent_calcs_claims_reviews` | 改净利润 → 3 个计算失效、结论 stale、旧复核 stale | 不证明跨任务传播（见 M） |
| `test_e_unrelated_metrics_keep_their_reviews` | 无关指标仍 accepted、门禁原因为空 | — |
| `test_f_recalc_does_not_revive_old_review` | 重算产生新结论 pending；旧结论被替代、旧复核仍 stale | — |
| `test_g_formal_report_only_after_fresh_review` | 可回溯改值 → 新结论 pending → 接受后才进正式报告 | 不证明真实人审 |
| `test_h_latest_decision_wins` | accept→reject 后最新决定生效，正式报告纳入 0 | — |
| `test_i_commit_rejected_when_basis_changed` | **版本不变**、仅依据变化也会让旧提交被拒 | — |
| `test_j_review_idempotency` | 同 key 重放返回原事件；同 key 换决定冲突；新 key 追加 seq=2 | — |
| `test_k_reextract_keeps_manual_decisions` | 拒绝/纠正的事实重抽为 `kept`，差异进候选，其余照常复用 | 不证明通用合并策略 |
| `test_l_state_persists_across_processes` | 两个独立进程读到的状态/依据/审计一致 | 不证明崩溃恢复 |
| `test_m_two_tasks_same_pdf_are_isolated` | 两任务事实身份不重叠；不指定 `--task` 时拒绝合并（退出码 3） | — |
| `test_n_missing_input_is_reported_not_filled` | 缺输入 → `blocked` + 排除项写明，不补数 | — |
| `test_o_formal_report_excludes_stale_and_pending` | 正式报告只含 1 条；纳入区不含待复核/被替代项；被纳入结论只引用有效计算 | 不证明结论本身为真 |
| `test_p_commit_after_state_change_refuses_to_publish` | 预览后改事实 → 提交冲突（退出码 5）、快照 conflict、无产物；重复提交被拒 | 不证明并发多写者安全 |

### 7.2 `tests/regression/test_phase2b_extract_rules.py`（6 条）

缺口 4、5 在真实样例上不复现（样例确实两处披露、两值确实不等），因此用**被测规则原文**回归：

| 用例 | 证明什么 |
|---|---|
| `test_single_quarter_equal_to_ytd_is_not_an_error` | 单季值等于累计值时不判错，判定只看期间/列/位置 |
| `test_single_quarter_checks_still_catch_a_real_mix` | 对照：真取到同一列/同一期间时结构判定必须失败 |
| `test_single_page_disclosure_is_not_cross_table_pass` | 只喂一页表格时输出"单处披露…不构成跨表核验" |
| `test_two_pages_disclosure_is_a_real_cross_table_check` | 正向对照：两页参与时才给"跨表一致"，且列出两处页码 |
| `test_missing_asset_growth_disclosure_is_reported_as_uncovered` | 缺披露 → `ok=False`、`basis="未覆盖"` |
| `test_asset_growth_uses_half_unit_not_hardcoded_tolerance` | 容差来自 `half_unit(2 位小数)=0.005`，不是硬编码 |

### 7.3 `tests/unit/test_intent_contract.py`（25 条，不接模型）

| 用例 | 证明什么 |
|---|---|
| `test_layer_is_off_by_default` | 开关默认关；关闭时返回"未知 + 需澄清"，不猜 |
| `test_disabled_layer_never_guesses_a_write` | 关闭时零写提案，且给出原因 |
| `test_minimize_is_a_whitelist_not_a_dump` | 只发白名单字段；轮次/对象被截断；金额被抹；不含财报/历史键 |
| `test_context_fingerprint_tracks_content_not_length` | 摘要随内容变，不随长度变 |
| `test_unknown_capability_is_rejected_at_construction` | 能力名是闭集 |
| `test_undecided_states_never_produce_a_step` | 未知/需澄清/混合 → 零提案 |
| `test_multiple_candidates_are_treated_as_mixed` | 多候选按混合处理 |
| `test_low_confidence_is_recorded_not_proposed` | 低于阈值不提案；等于阈值放行 |
| `test_missing_confidence_counts_as_uncertain` | 没给概率按不确定处理 |
| `test_capability_outside_allowed_scope_is_refused` | 能力越界拒绝 |
| `test_write_kinds_are_proposals_requiring_a_human` | 7 种写意图都只有提案、都要人执行 |
| `test_review_decision_cannot_be_expressed_here` | 结构上无法表达 accept/reject |
| `test_read_only_kind_is_also_not_executed` | 只读也不执行 |
| `test_advisory_flag_is_structural` | `advisory` 恒 True，改不动 |
| `test_model_versions_are_recorded_and_mismatch_flagged` | 固定版本 vs 响应版本不一致要标出 |
| `test_record_decision_only_writes_audit` | 记录只写审计，业务表计数不变 |
| `test_record_decision_keeps_no_raw_utterance` | 审计里不留原话，只有摘要与形状 |

（参数化展开后共 25 条。）

### 7.4 全量基线

`271 passed`（本机 83 秒，2026-11-06）。构成：215（Phase 1 / 1.1 / 2A）+ 25（CLI）+ 6（抽取规则）
+ 25（意图契约）。

---

## 8. Phase 3A 增量（8 + 15 + 浏览器 23）

### 8.1 `tests/cli/test_phase3a_workspace.py`（8 条，subprocess 调 CLI）

基座改用 `--mode drill` 建库（脚本模拟人审必须发生在演练工作区）；
另有 `normal_db` 夹具专门验证"正常库进不来"。

| 用例 | 证明什么 | 不能证明什么 |
|---|---|---|
| `test_normal_workspace_refuses_script_review` | 正常库 `--source test` 退出码 3，且不写入任何复核事件 | 不证明真的有人审过 |
| `test_normal_workspace_human_review_still_unlocks_formal_report` | 同一入口换 human 就能发布 → 拒的是来源不是能力 | —— |
| `test_normal_workspace_empty_formal_report_is_not_a_pass` | 空报告写明"没有任何结论通过门禁"与排除原因 | 不证明财报没问题 |
| `test_drill_workspace_accepts_script_review_and_marks_product` | 演练库可走完整流程，产物 `qualification=drill`、标题带"演练" | 不证明流程等价于真实作业 |
| `test_drill_workspace_is_named_in_tasks_and_reports` | 任务与产物列表都显示模式与资格 | —— |
| `test_mode_cannot_be_switched_by_a_request` | 对已有库传不同 `--mode` → 退出码 3，库内登记不变 | 不证明多进程并发 |
| `test_mode_is_recorded_at_creation_and_read_only` | 模式来源 `created`，两库各自独立 | —— |
| `test_review_source_choice_is_still_closed_set` | `--source rule` 连参数层都进不来（退出码 2） | —— |

### 8.2 `tests/integration/test_web_workbench.py`（15 条，真实 HTTP）

启动真实 `ThreadingHTTPServer`（端口 0 自动分配），用 `urllib` 调接口。
**这不是交互验收**，只证明服务端行为；页面可达性见 §8.3。

覆盖：页面带令牌、无令牌/异源/非 JSON 三种拒绝、导入不产生复核事件、
同文件重复导入幂等、未知样例编号拒绝、读接口不改版本与复核数、
文档只服务"已登记且哈希一致"的文件、演练库确认落 `confirmed_rule`、
过期版本 409、依据不符 409、缺依据 400、预览摘要绑定导出（旧摘要被拒）、
未实现接口 404。

### 8.3 `tools/phase3a_browser_check.py`（23 项，真实 Chrome + CDP）

本机 Chrome `--headless=new`，通过最小 CDP 客户端（`tools/cdp.py`）执行 `Runtime.evaluate`
点击与读取，`Page.captureScreenshot` 截图。产物：`docs/screenshots/*.png` 与
`browser_check.json`。**脚本点击 ≠ 真实用户独立验收**，这一条写进报告与文档。

A 页面可打开 / A2–A4 任务与文档身份 / B 查看不改状态 / B2 详情含原文与历史 /
C 确认 / D 改值+标记+失效 / E 无关指标不受影响 / F 重算回到待复核 /
G 复核后才有资格 / G2 依据摘要可见 / H 最新决定生效 / N 导出可打开且标注演练 /
N2 非正式标注 / N3 报告要素齐全 / N0 导出前有可纳入结论 / Q1 模型关闭 / Q2 零外发请求 /
R 未实现入口无假结果 / S 说明页 / L 重开可恢复。

### 8.4 全量基线

`320 passed`（本机 102 秒）。构成：131 unit + 40 case + 44 integration + 5 property
+ 67 regression + 33 cli。

## comparison-v1 回归（2026-11-08）

人工核对PDF第2页为oracle，旧实现先失败：比较列期间错误、已人工确认的旧比较进入模型。修后验证真实PDF、两组其他日期/交换列、歧义第三列、持久化重启、重复抽取、旧人工身份冲突、当前与历史计算阻断、间接计算依赖/模型/报告阻断、v4旧行保留迁移。合成历史计算明确为测试快照，不冒称财务计算成功。实际UI在新隔离库检查同一来源关系，不接真实模型。

## 真实回执后的离线反例

integration/test_post_live_fixes.py覆盖单项/全量/依赖/循环/候选、公式原样与改写/扩展/未知引用/额外100金额、披露value_ref=null、成功与拒绝响应状态、Jev451归因和真实回环HTTP入口。永久test_double，零真实联调；历史D1/D2/H1只读回放另留.git-local/post-live-fixes/，不改原草稿状态。

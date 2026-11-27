# Invariants.md（Phase 1 修订版）

> 约束编号沿用 F01–F10；**G 系列不改含义**，但把原先的 G5 拆成 G5a/G5b/G5c 三个**内部子判定**，
> 且明确：几个布尔字段**不构成可靠的语义支持证明**。每条给出「代码检查位置 / 失败处理 / 自动化测试」。

---

## 0. 五层检查必须分别报告（不得互相冒充）

| 层 | 判定对象 | 能力边界 | 代码位置 |
|---|---|---|---|
| L1 结构与类型 | 字段齐备、枚举合法、ID 可解析 | 能证明"格式对"，**不能**证明"值对" | `domain.py`, `gates.py::structural_check` |
| L2 算术与口径 | 单位/币种/期间/口径一致，公式可复算 | 能证明"算得对"，**不能**证明"输入对" | `calc/engine.py` |
| L3 引用定位 | 事实能回到 doc/page/quote | 能证明"引得到"，**不能**证明"引文支持结论" | `gates.py::citation_check` |
| L4 断言支持审查 | 主体/指标/数值/单位/期间/条件/否定/版本逐项核对 | 只给出**结构化核对结果**，不等于语义已证明 | `gates.py::support_review` |
| L5 人工复核 | 复核人逐条决定 | 能证明"有人负责"，**不能**证明"结论必然正确" | `gates.py::review_gate` |

> 任何文档、报告、界面文案都不得把 L1–L3 通过表述为"结论已核验"。正式报告必须能列出未完成项。

---

## 1. 十条不变量

### F01 身份与任务隔离
- **约束**：事实/计算/证据/线索必须同属一个 `issuer_id + entity_id`（合并/母公司/子公司不混用），且同属一个 `task_id`。
- **检查位置**：`store/repo.py`（所有查询强制 `task_id=?`）、`calc/engine.py::_check_entity`
- **失败处理**：`EntityMismatch` / `TaskIsolationViolation` → 该计算 `not_supported(entity_mismatch)`；跨任务读取直接抛错
- **测试**：`case/test_isolation.py::test_*`、`property/test_properties.py::test_tasks_never_leak`

### F02 期间与口径一致
- **约束**：区分期末时点 / 期间累计 / 单季；同比 / 环比 / 较年初；合并 / 母公司；调整前 / 调整后。不可比即不可比，不静默比较。
- **检查位置**：`calc/engine.py::_check_period`、`calc/specs.py`（每 spec 声明所需 `period_type`）
- **失败处理**：`incomparable` → `status=not_supported`，写明"累计 vs 单季不可比"
- **测试**：`unit/test_calc_engine.py::test_ytd_vs_quarter_not_comparable`、`case/test_sample_601328.py::test_eps_ytd_vs_q_not_comparable`

### F03 单位与币种正确
- **约束**：单位按字段保存；不同币种不得相加；百分比 / 百分点 / 倍数 / 金额 / 每股金额分别处理。
- **检查位置**：`numbers.py`（`UnitCode` 与倍率表）、`calc/engine.py::_check_units`
- **失败处理**：`unit_mismatch` / `currency_mismatch` → 拒绝计算；单位缺失 → 事实 `confirmation=ambiguous`
- **测试**：`unit/test_numbers.py::test_money_vs_per_share_incompatible`、`test_pct_vs_pp_not_addable`

### F04 抽取事实可定位
- **约束**：进入计算的事实必须带 `evidence_id`，且 `quote` 能在该页命中；证据不足保持 `unconfirmed`。
- **检查位置**：`gates.py::citation_check`、`domain.py::FactRevision.requires_confirmation`
- **失败处理**：无证据 → 不进计算；`partial` 文档 → 缺口清单入报告
- **测试**：`unit/test_fact_model.py::test_missing_evidence_requires_confirmation`

### F05 数值来源唯一
- **约束**：金额/比率/增长/差额只由 `calc/engine.py` 产生；模型只引用 `calc_ref` / `fact_ref`；四个视图读同一快照版本。
- **检查位置**：`calc/engine.py` 为唯一计算入口；`views.py` 只接受快照；`numrefs.py::classify_numbers`
- **失败处理**：无来源业务数字 → `UnsourcedNumber`；视图不允许自行计算（无计算依赖）
- **测试**：`case/test_views.py::test_number_scan_*`、`test_views_render_from_snapshot_only`

### F06 局部修改守范围
- **约束**：只改授权字段及其明确依赖；同时校验"该变的变了"和"该保持的没变"。
- **检查位置**：`tx/patch.py::apply_patch`（`_verify_scope`）
- **失败处理**：`ScopeViolation` → 整笔回滚，不留部分成功
- **测试**：`case/test_patch.py::test_extra_change_rolls_back`

### F07 证据支持具体断言
- **约束**：来源存在 ≠ 支持结论；逐项核对主体/指标/数值/单位/期间/适用范围/否定/版本。
- **检查位置**：`gates.py::support_review`（输出 8 维结构化结果 + 未覆盖项说明）
- **失败处理**：`partial`/`unsupported` → 该条 `can_publish=false`，**不影响**其他条目
- **测试**：`case/test_gates.py::test_support_review_dimensions`

### F08 失败不冒充成功
- **约束**：工具失败、服务未起、无语料、解析失败、模型未调用，均以真实状态落库。
- **检查位置**：`domain.py` 枚举无默认值；`store/repo.py` 不接受"省略状态"；`gates.py::can_*`
- **失败处理**：缺失状态即 `StateUnknown`；`model_meta.mode=none` 计入"未调用"
- **测试**：`case/test_gates.py::test_failed_record_persisted`、`integration/test_cancel.py`

### F09 复核绑定版本
- **约束**：复核记录绑定 `(claim_version, review_basis_hash)`；被引用修订变化 → `stale=1`。
- **检查位置**：`tx/patch.py::_invalidate_downstream`、`gates.py::review_gate`
- **失败处理**：`stale` 复核不计入通过；导出被拒并列出原因
- **测试**：`case/test_patch.py::test_review_stale_after_fact_change`

### F10 发布门禁不可绕过
- **约束**：未复核/已过期/无支持的条目不得进入正式结论；**没有** bypass 开关。
- **检查位置**：`gates.py::export_gate`（无 `allow_stale` 参数）
- **失败处理**：拒绝导出并返回逐条原因；数据缺口如实列出，不阻断其余合格内容
- **测试**：`case/test_gates.py::test_export_gate_signature_has_no_bypass`、`test_export_allows_partial_with_gaps_listed`

---

## 2. 状态保存与门禁的关系（修订）

四个问题分开回答，互不牵连：

| # | 问题 | 允许条件 | 反例（旧项目做法） |
|---|---|---|---|
| 1 | 能否**保存**观测/缺口/失败记录 | 恒允许 | 事务回滚把失败日志一起删掉 |
| 2 | 能否**用于计算** | `active` + `confirmed_*` + 证据定位 | 未确认值直接参与计算 |
| 3 | 能否**发布**该条结论 | `supported` + `accept` 复核 + 未 `stale` | 一条无证据就把全篇结论一起拒 |
| 4 | 能否**导出**正式报告 | 报告实际纳入的条目全部可发布；缺口列出 | 有一条未复核就永久禁止导出全部 |

**审计日志独立提交**：`tx/audit.py` 用**独立连接/独立事务**，业务回滚不影响审计；审计不因回滚而消失。
**禁止**在长下载/模型调用期间持有 SQLite 写事务：写事务只在短提交段内持有。

---

## 3. 文档级纪律

- **D1** 阈值只能来自 `calc/specs.py` 的 `Tolerance` 对象，代码中不得出现散落的 `0.01`。
- **D2** 门禁以结构化错误对象返回，不用 `assert` 承担业务判定。
- **D3** 不改写原文：`fact_revision` 只追加；`quote` 只记录。
- **D4** 任何"已核验/已通过"结论必须能指向具体 L1–L5 记录，否则视为未验证。
- **D5** 样例只能证明"该样例范围"，不得外推为通用准确率。

---

## 4. Phase 1.1 新增/加严的不变量（F11–F16）

这一节是定向修复的产物：每一条都先有**可复现的缺口证据**（`docs/phase11_gap_probe_before.txt`），
再补一条**从服务入口触发**的回归测试，最后用 `docs/phase11_probe_after.txt` 证明被挡住。

### F11 计算入口只接受引用，不接受调用方自造的值
- **约束**：`service.run_calc` / `run_calc_historical` 的每个角色只接受 `FactRef(fact_id, revision_no)`
  或 `CalcRef(calc_id)`；值、单位、币种、主体、期间、修订状态**一律由服务端从仓储解析**，
  再走 `gates.can_use_in_calc`。传 `CalcInput`、传裸值、传 `float` 都直接拒绝。
- **检查位置**：`service.py::_resolve_input`、`gates.py::can_use_in_calc`
- **失败处理**：`InvalidInput`（入口拒绝）/ `FactNotUsable`（列出每条拒绝原因）/ `CalcNotUsable`
- **测试**：`regression/test_phase11_calc_entry.py`（12 条）

### F12 事实变更必须按依赖闭包失效
- **约束**：事实新增修订、确认状态变化、否定、以及 `put_fact` 同键重写，都要触发
  `deps.invalidate`：`事实 → 计算 → 计算 → …`（传递闭包）→ `线索`（直接引用事实的 + 引用受影响计算的）
  → `复核`（置 `stale=1`）。只标失效，不删证据、不删原文、不删历史。
- **检查位置**：`deps.py::invalidate`（唯一实现，所有写入口都调它）
- **失败处理**：计算 `invalidated=1`；线索 `review_state=stale`；`export_gate` 把两者都排除
- **测试**：`regression/test_phase11_invalidation.py`（6 条，含 A→B 两级传递）

### F13 发布判定只有一个实现，且只认"最新一次复核"
- **约束**：`gates.publish_reasons` 是唯一判定；`can_publish` 与 `export_gate` 都调它。
  复核记录是**可追加事件**（`review.seq` 任务内稳定递增，排序 `ORDER BY seq, rowid`），
  "曾 accept"不算通过，只有**最新一条**是 accept 且 `review_basis_hash == claim_basis_hash` 才算。
- **检查位置**：`gates.py::publish_reasons` / `latest_decision` / `claim_basis_hash`
- **失败处理**：逐项列出 `reasons`，不合并、不吞掉
- **测试**：`regression/test_phase11_review_export.py`（12 条）

### F14 同一报告在不同任务里是不同文档身份
- **约束**：`doc_id(task, listing, report_type, period_start, period_end, variant_no)` 含任务作用域；
  底层文件仍按 `sha256` 内容寻址去重。同任务同 `sha256` 默认复用，`reimport=True` 才新增 variant
  并写 `supersedes_doc_id`，不覆盖旧行。
- **检查位置**：`ids.py::doc_id`、`service.py::import_document`
- **失败处理**：跨任务读取仍抛 `TaskIsolationViolation`；重复导入返回 `reused=True`
- **测试**：`regression/test_phase11_document.py`（5 条）

### F15 计算输入必须完整持久化并可原样回读
- **约束**：`calc_input` 保存 值/单位/币种/主体/期间起止/期间类型/原始值/原始单位/`snapshot_complete`，
  回读时口径字段不得为空、不得用 `date.min` 之类哨兵顶替。旧库升级后历史行标
  `input_snapshot="legacy_incomplete"`、`inputs=()`，`get(strict_snapshot=True)` 抛 `SnapshotIncomplete`。
- **检查位置**：`store/repo.py::CalcRepo.save/_row`、`store/db.py::_upgrade_to_v2`
- **失败处理**：不完整快照**不参与**发布判定（`publish_reasons` 检查 `input_snapshot`）
- **测试**：`regression/test_phase11_snapshot.py`（3 条，含 v1→v2 迁移）

### F16 补丁身份三分：请求身份 / 业务对象 / 内容摘要
- **约束**：`patch_id = hash(task, request_key, payload_hash)`。
  `request_key` = 显式 `idem_key`，否则 `auto:{COUNT+1}`（**不**用业务对象当身份）；
  `payload_hash` 覆盖 值/原因/来源/确认/单位/币种/文档/列/证据/备注/修订号，
  但**不含** `expected_version` —— 它是并发令牌，不是内容。
- **检查位置**：`tx/patch.py::apply_patch`、`service.py::revise_fact`
- **失败处理**：同 key 不同内容 → `IdempotencyConflict`；`expected_version` 落后 → `VersionConflict`
- **测试**：`regression/test_phase11_patch_identity.py`（6 条）

---

## Phase 2B 增量（F17–F22）

### F17 复核来源三分，只有 human/test 构成复核资格
- **约束**：`review.source ∈ {human, test, rule, system, unknown}`；
  `gates.PUBLISH_REVIEW_SOURCES = ("human", "test")`。`extract` 只写 `confirmed_rule`，
  **从不**写复核事件。v2→v3 迁移把 `reviewer LIKE 'rule:%'` 的历史事件回填为 `source='rule'`：
  审计保留、发布不放行。
- **检查位置**：`gates.py::publish_reasons`、`service.py::review_claim(source=...)`
- **失败处理**：`source` 不在白名单 → "复核来源为 X，不构成人工复核"；CLI 层 `--source` 只接受
  `{human,test}`，非法值退出码 2
- **测试**：`cli/test_phase2b_gaps.py::test_gap1_*`、`::test_review_source_is_explicit_and_limited`

### F18 结论按指标原子化，一条结论只引用自己的计算/事实/证据
- **约束**：`Metric(metric_code, spec_code, name, fact_codes, emphasis)`；`claim.metric_code` 落库；
  `build_claims` 只使用 `publishable` 的计算；同 metric 的旧结论被新结论 `superseded_by`，
  不同 metric 互不影响。
- **检查位置**：`extract/verify.py::METRICS/build_claims`、`store/repo.py::list_by_metric/supersede`
- **失败处理**：计算 `blocked` → 说明原因、不生成结论；结论文字必须对应指标口径（不得换成别的净利润）
- **测试**：`cli/test_phase2b_cli.py::test_e_*`、`::test_f_*`、`::test_o_*`

### F19 重复抽取不覆盖人工决定
- **约束**：同值同证据且 ACTIVE → 复用并**保留原确认状态**；上次被拒绝 → 不复活；
  人工确认/纠正/覆盖过 → 不静默覆盖；差异一律进 `fact_candidate` 待处理。
- **检查位置**：`extract/persist.py`（四条分支）、`store/repo.py::CandidateRepo`
- **失败处理**：`decision=kept` + `note` 说明原因；事实保持原值与原确认状态
- **测试**：`cli/test_phase2b_gaps.py::test_gap3_*`、`cli/test_phase2b_cli.py::test_k_*`

### F20 人工改值不冒称披露原文
- **约束**：`correction` 若新值在已定位原文片段里找不到同值数字 → 自动打 `raw_mismatch`；
  `override` → `MANUAL_OVERRIDE`；`assumption` → 独立 `assumption` 表，不覆盖事实、不进计算。
  原文 `raw_value_str` / `raw_text` 永久保留。
- **检查位置**：`service.py::_traceable_in_source/revise_fact/_record_assumption`、`gates.py::fact_publish_reasons`
- **失败处理**：`publish_reasons` 拒绝"人工覆盖值"与"与已抽取原文不一致"，该链上的结论不进正式报告
- **测试**：`cli/test_phase2b_cli.py::test_c_*`、`::test_c2_*`

### F21 正式报告只能由发布快照生成
- **约束**：`plan()` 按当前状态算纳入/排除/摘要 → `prepare()` 冻结快照 → `commit()` 渲染临时文件、
  重算 `plan()` 比对 `digest` 与 `task_version`，一致才 `os.replace`；同名不同内容自动换名。
  `current_status()` 用**当前**门禁重判历史快照。
- **检查位置**：`report.py::plan/prepare/commit/current_status`
- **失败处理**：不一致 → `snapshot.status=conflict` + `ExportConflict`（退出码 5），不落文件；
  空报告 → `current_status` 明说"不含任何通过门禁的结论，不能作为核验通过证明"
- **测试**：`cli/test_phase2b_cli.py::test_i_*`、`::test_p_*`

### F22 缺口如实：单处披露、未覆盖、不补数
- **约束**：跨表核验要求 `len(places) >= 2`；只有一处时写"未取得第二处可比披露；本条不构成跨表核验"。
  资产增幅缺披露时写"本条未覆盖（不以重算成功冒充已核验）"。单季值等于累计值是**合法**情形，
  判定只看期间/列/位置，不看数值是否不相等。
- **检查位置**：`extract/pipeline.py::_cross_checks`、`extract/verify.py::disclosure_checks`
- **失败处理**：缺口字段保持 `missing`/`ambiguous`，不填猜测值；依赖它的计算 `blocked`
- **测试**：`regression/test_phase2b_extract_rules.py`（6 条）、
  `cli/test_phase2b_cli.py::test_n_*`

---

## Phase 3A 增量（F23–F26）

### F23 发布资格由**工作区模式**决定，且模式不可由请求切换
- **约束**：`workspace_meta.mode ∈ {normal, drill}`，在**建库时**写入，之后只读；
  `gates.publish_review_sources(mode)`：`normal → (human,)`、`drill → (human, test)`；
  模式读不出来按 `normal`（最严格）处理。
  正常库的 `review --source test` 直接拒绝（退出码 3）；演练库允许，但产物资格是 `drill`。
- **检查位置**：`store/db.py::Store._init_mode`、`gates.py::publish_review_sources`、
  `service.py::review_claim`、`report.py::_qualification`
- **失败处理**：对已有库传不一致的 `--mode` → `WorkspaceModeMismatch`（退出码 3）；
  没有 `--force/--skip/--allow-test` 之类的门禁旁路
- **测试**：`cli/test_phase3a_workspace.py`（8 条）

### F24 CLI 与工作台共用一套业务规则
- **约束**：只读视图只有 `api.py`（不含写函数）；写操作只有 `actions.py`；
  两者都调 `Workspace` / `report`。页面**不做任何业务计算**，不解析 CLI 字符串。
- **检查位置**：`api.py`、`actions.py`、`cli.py`（六个写命令已改为委派）、`web/server.py`
- **失败处理**：视图函数只读、无副作用；写接口在服务端校验 `expect_version` /
  `expect_basis` / `expect_digest`
- **测试**：`integration/test_web_workbench.py`（15 条）、`cli/test_phase2b_*.py`

### F25 意图上下文：最小化 / 脱敏 / 语义保留分开，截断可观测
- **约束**：数值换**稳定占位符**（同值同号、异值异号，跨字段共享编号空间），
  年份/日期/序号/单位后缀保留；映射只在本地；截断返回 `truncation[]` 且末尾否定优先保留；
  轮次被预算丢掉要写进 `degraded`。
- **检查位置**：`intent.py::Redactor / minimize / _cut`
- **失败处理**：不发送原数字；不把 `600/650` 抹成同一个符号；不静默截断
- **测试**：`unit/test_intent_contract.py`（脱敏 3 条、截断 2 条、锚点 1 条）

### F26 评测五维分开，`executable=False` 不算判断正确
- **约束**：`intent_eval.evaluate()` 分 `model / code / task / gates / cost / versions`；
  被代码拦下的危险写提案仍计入模型误判；混合任务按**子任务**分母算召回；
  全 unknown / 全 clarify 不能通过可用性门槛；阈值标注 `uncalibrated_placeholder`。
- **检查位置**：`intent_eval.py`
- **失败处理**：报告里同时给样本量、分母与零事件上界（`3/n`，注明近似）
- **测试**：`unit/test_intent_eval.py`（13 条）

## F27 比较比例须绑定来源口径

新两时点比较以当前时点建身份并保存比较基期与增减列。旧比较缺元数据或期间/列不匹配，计算、历史复算、解释材料、披露核对、间接计算依赖及发布入口均拒绝采信。手工确认不豁免口径门禁。旧库重抽不自动新建第二条有效比较事实，差异记候选等待显式迁移。测试：integration/test_comparison_semantics.py。

## F28 解释材料与数值权限同范围

局部请求所有可信事实、计算、证据、模板结论、候选绑定和关注点共享material_closure。依赖可补入，无关资料不得借模板或旧task.focus进入模型。公式常量仅可出现在本条实际引用的完整原公式内，不扩大业务数字权限。事实与计算value_ref角色分开，见PostLiveFixes.md。

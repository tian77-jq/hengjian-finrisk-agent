# DomainModel.md（Phase 1 修订版）

> 项目：财报核验与风险线索 Agent　范围：单公司、单份定期报告、`task_type=risk_review`
> 版本：v2（按 2026-11-06 修订意见改写事实身份、修订分层、数字引用与状态模型）
> 本文件描述**已实现**的对象与约束，不描述计划中的界面与平台适配。

---

## 0. 建模原则

1. **稳定身份 + 语义键 + 不可变修订**：对象 ID 不随内容变化；内容以只追加的修订表达。
2. **四层数值分离**：披露原文 → 抽取字面量 → 标准化值 → 计算结果；模型解释只引用计算与事实 ID。
3. **状态可保存，结论可阻断**：允许把 `extracted / pending / partial / blocked / failed / rejected / unknown` 落库；
   是否可用于计算、是否可发布、是否可导出，是**另外三个独立判定**（见 §5）。
4. **不把"代码检查通过"当"语义正确"**：结构、算术、引用定位、断言支持、人工复核分别记录（见 `Invariants.md` §2）。

---

## 1. 身份与 ID 规约

| 对象 | ID 形式 | 稳定性 | 说明 |
|---|---|---|---|
| 发行人 | `ISS-{统一社会信用代码 \| market:code}` | 永久 | 主体身份，不随任务变化 |
| 上市标的 | `LST-{market}:{code}` | 永久 | 如 `LST-SSE:601328` |
| 报表主体 | `ENT-{issuer}::{consolidated\|parent}[::{sub}]` | 永久 | 合并 / 母公司 / 子公司分别成键，**不可互换** |
| 任务 | `TSK-{16hex}` | 永久 | 任务标识，**不等于访问权限** |
| 运行 | `RUN-{16hex}` | 永久 | 一次执行；取消、审计、工具日志挂在 run 上 |
| 文档 | `DOC-{16hex}` | 永久 | `task + listing + report_type + period + variant_no`（**含任务作用域**，见 §7） |
| 事实 | `FCT-{16hex}` | 永久 | 由**语义键**哈希得出，不含修订号 |
| 事实修订 | `REV-{fact_id}-r{NNN}` | 永久 | 只追加，`r001` 起 |
| 证据 | `EV-{16hex}` | 永久 | 文档 + 页 + 块 + 锚点 |
| 计算 | `CAL-{16hex}` | 永久 | 由 `spec + 输入引用(含修订号)` 哈希得出 |
| 断言/线索 | `CLM-{16hex}` | 永久 | 任务内序号并入哈希 |
| 复核 | `RVW-{16hex}` | 永久 | 绑定被复核对象的版本 |
| Patch | `PAT-{16hex}` | 永久 | 一次逻辑修改 |
| 工具执行 | `TEX-{16hex}` | 永久 | 一次真实调用 |

**事实语义键**（决定 `FCT-` 哈希，字段顺序固定）：

```
field_code | entity_id | basis | adjustment
           | period_start ~ period_end | period_type
           | unit_code | currency
```

- **不进入**键：`doc_id`、`column_label`（原文列头）、`raw_text`、页码、修订号。
  → 同一指标在新文档版本中重新抽取，产生**同一事实的新修订**，不会生出第二个事实。
- **进入**键：期间起止与类型 → `2026年1-9月` 与 `2025年1-9月` 天然是两个事实，不会互相覆盖；
  单位与币种 → 单位不同即不同数量，避免"百万元"与"元"被当作同一事实的两次修订。
- 权衡（明确记录）：单位写错属**抽取错误**时，会表现为"新事实出现 + 旧事实保留"，
  由 `supersede` 与复核关闭旧事实；这比"静默改写同一事实的单位"更安全。

---

## 2. 实体

### 2.1 Task
`task_id, task_type(risk_review), issuer_id, listing_id, period_start, period_end, period_type, report_type, focus[], data_asof, state, version, created_at`

- `state`：`created / in_progress / awaiting_review / reviewed / exported / canceled / failed`
- `version`：任务级乐观锁；任何 Patch 提交后 +1。
- **task_id 只做逻辑隔离**：首版是单用户本地应用，所有仓储方法强制带 `task_id` 过滤；
  未实现身份认证，因此**不声称已验证多租户隔离**。

### 2.2 ReportDocument
`doc_id, task_id, listing_id, report_type, period_start, period_end, variant_no, file_id, file_sha256, byte_size, page_count, source_url, announcement_id, disclosure_ts, audit_status, parse_status, parser_name, parser_version, obtained_at, supersedes_doc_id`

- `variant_no`：同标的同报告期的第 n 份文件（更正版、修订版）。哈希不同 → 新 variant，不覆盖。
- `parse_status`：`ok / partial / failed`；`partial` 必须附缺口清单，不得静默降级为 `ok`。

### 2.3 Evidence
`evidence_id, task_id, doc_id, page, block_type(table_cell|para|header|footnote), bbox, quote, quote_sha256, section_title, locator_hint, obtained_at`

- `quote` 必须是该页可复核的连续原文；`quote_sha256` 用于检测事后篡改。
- `locator_hint` 记录列头/行标签等人类可读定位（如"合并利润表·1月1日至9月30日·2025年"）。

### 2.4 Fact 与 FactRevision（核心修订）

**Fact**（身份，不含数值）：`fact_id, task_id, semantic_key, field_code, entity_id, basis, adjustment, period_start, period_end, period_type, unit_code, currency, created_at`

**FactRevision**（不可变内容层）：

| 字段 | 含义 |
|---|---|
| `revision_id, fact_id, task_id, revision_no` | 只追加，`r001` 起 |
| `origin` | `disclosure`（原文抽取）/ `manual_correction`（人工纠正）/ `manual_override`（人工覆盖）/ `re_extract`（新文档版本重抽） |
| `doc_id` | 该修订取自哪份文档（见 2.2 的 variant） |
| `column_label` | 原文列头，如「2025年1-9月」「7月1日至9月30日止3个月期间」 |
| `raw_text` | 原文片段（含单位与列头上下文） |
| `raw_value_str` | 抽取出的字面量，如 `(55,795)`、`73 310 ,` |
| `normalized_value` | 标准化值，**Decimal 字符串**，如 `-55795` |
| `scale, unit_code, currency` | 字段级单位与倍率（不按整份 PDF 套用） |
| `evidence_id` | 证据引用；为空即"未定位" |
| `status` | `active / superseded / rejected` |
| `confirmation` | `unconfirmed / ambiguous / confirmed_rule / confirmed_human` |
| `ambiguity_flags` | JSON 数组，如 `["repaired_thousands","footnote_attached","unit_inferred"]` |
| `derived_from_calc` | 非空即"推导值"，界面与导出必须标注 |
| `revision_hash` | 内容哈希，检测事后改动 |
| `supersedes` | 被替代的 `revision_id` |

**分层保存的三件事**（同一事实可同时存在）：

```
r001 disclosure   raw_text="营业收入 … 199,645"  raw_value_str="199,645"  normalized=199645  evidence=EV-…
r002 manual_correction  raw_text=null  raw_value_str="199645"  normalized=199645  note="人工核对第12页"
```
- 原文层**永不修改**；人工层是**新增修订**，不就地覆盖。
- `effective_revision(fact)` = 最新 `active` 修订；旧修订仍可按 `revision_no` 追查。
- **calc 必须显式引用 `(fact_id, revision_no)`**，不允许"跟随当前值"（见 `CalcSpec.md` §3）。

### 2.5 Calculation
`calc_id, task_id, spec_code, spec_version, formula, result(Decimal|null), unit_code, precision, rounding, status, reason, tolerance, code_version, created_at, invalidated`

- `status`：`applied / skipped / not_supported / blocked / failed`
- `reason`：`zero_denominator / negative_base / missing_input / incomparable / unit_mismatch / currency_mismatch / period_mismatch / insufficient_sample / out_of_scope`
- **输入快照**：每条输入存 `role, kind(fact|calc), ref_id, revision_no, snapshot_value`，保证事后可复算。

### 2.6 Claim / RiskClue
`claim_id, task_id, claim_type(numeric|consistency|qualitative), text, support_status(supported|partial|unsupported|no_evidence), review_state(pending|accepted|questioned|rejected|stale), model_meta, superseded_by`

- `claim_ref(kind=fact|calc|evidence|document, ref_id, revision_no)` 逐条记录引用。
- `model_meta`：`{provider, model_id, mode: auto|manual_session|none, prompt_version}`；
  `mode=none` 表示**未调用模型**，不得计入模型成绩。

### 2.7 Review
`review_id, task_id, claim_id, claim_version, review_basis_hash, decision(accept|question|reject), reviewer, note, created_at, stale`

- `review_basis_hash` = 该 claim 引用的全部 `(ref_id, revision_no, revision_hash)` 的哈希。
  任一被引用修订变化 → 旧复核 `stale=1`，导出前需重审。

### 2.8 Patch
`patch_id, task_id, target_ref, changed_fields[], preserved_fields[], expected_version, reason, recompute_scope[], origin_utterance, status(staged|committed|rejected), idem_key, payload_hash`

### 2.9 ToolExecution
`exec_id, run_id, task_id, node, tool_id, params_redacted, started_at, ended_at, status(ok|failed|timeout|skipped|unauthorized|not_invoked), error_class, retry_of, result_ref, cost`

---

## 3. 状态机

**FactRevision**
```
extracted(unconfirmed) --确认--> confirmed_rule / confirmed_human
        |                              |
        +--歧义/缺口--> ambiguous ----+
        |                              |
        +--否定--------> rejected      +--新修订--> superseded
```
- 只有 `confirmed_*` 且 `status=active` 才允许进 N4 计算（`can_use_in_calc`）。
- `ambiguous` 与 `unconfirmed` **可以保存**，但不得参与计算；这是"保存 ≠ 使用"。

**Task**
```
created → in_progress → awaiting_review → reviewed → exported
             ↘ canceled / failed（可保存，不删记录）
```

---

## 4. 数值引用分类（替代"所有数字必须来自 calc_id"）

| 类别 | 关联对象 | 例 |
|---|---|---|
| 原始披露金额/比率 | `fact_ref(fact_id, revision_no)` | 「营业收入 215,653 百万元」 |
| 派生计算结果 | `calc_ref(calc_id)` | 「经营现金流为净利润的 2.8633 倍」 |
| 证券代码/日期/页码/公告 ID | 任务或文档元数据 | 「601328」「2026-09-30」「第 12 页」 |
| 文本结构编号 | 结构字段 | 「①」「F1」「N4」 |

- 模型**不得新增无来源的业务数值**；
- 合法事实与元数据**不得被误拦**（这正是旧规则"所有数字必须来自 calc"的问题）。

实现：`finrisk/numrefs.py::classify_numbers(text, allowed)` → `{matched:[], unsourced:[], metadata:[]}`。

---

## 5. 四种权限（互相独立）

| 判定 | 问题 | 依据 |
|---|---|---|
| `can_persist` | 能否把该记录写库 | 恒真（失败与缺口也要留痕） |
| `can_use_in_calc` | 能否进入 N4 | `status=active` 且 `confirmation∈{confirmed_rule,confirmed_human}` 且证据已定位 |
| `can_publish` | 能否进入正式结论 | `support_status∈{supported}` 且存在 `accept` 复核且未 `stale` |
| `can_export` | 能否导出正式报告 | 任务级门禁：报告实际纳入的条目全部满足 `can_publish`；数据缺口**如实列出**不阻断其余合格内容 |

---

## 6. 明确不做（Phase 1）

- 不做 PDF 解析与自动抽取（Phase 2）；样例数值以**冻结的人工核对夹具**提供，带页码与列头来源。
- 不做模型调用（Phase 3）；`model_meta.mode=none` 是合法状态。
- 不做产品入口（Phase 4）；仅内部 CLI 供测试与自检。
- 不声称多租户隔离、不声称自动抽取通用性、不声称行业风险阈值。

---

## 7. Phase 1.1 修订：文档身份、计算快照、复核序号

### 7.1 文档身份必须带任务作用域

旧 `doc_id(listing, report_type, period, variant)` 不含 `task`，导致**同一份 PDF 在第二个任务里导入
直接撞主键**（`UNIQUE constraint failed: document.doc_id`）。现在：

```
doc_id = hash(task_id, listing_id, report_type, period_start, period_end, variant_no)
```

- 底层文件仍按 `sha256` **内容寻址**去重，因此"两份一样的内容"不会重复存盘；
- 文档**登记**是任务内的事实，跨任务不合并；
- 同任务同 `sha256` 再次导入 → 复用（`reused=True`），`reimport=True` 才新增 variant
  并写 `supersedes_doc_id`，旧行保留。
- **测试**：`regression/test_phase11_document.py`。

### 7.2 `CalcInput` 保存完整口径，回读不得丢

`calc_input` 现在逐列保存：`value / unit_code / currency / entity_id / period_start /
period_end / period_type / source_value / source_unit_code / snapshot_complete`。

- 旧版只存 `value + unit_code`，回读后 `currency=''`、`period=date.min`、`period_type=instant`，
  等于"发布判定拿着一份假口径"。
- 迁移（schema v1 → v2）用 `ALTER TABLE ADD COLUMN` 非破坏完成；旧行 `snapshot_complete=0`，
  读出来 `input_snapshot="legacy_incomplete"`、`inputs=()`，**不填哨兵值**；
  `CalcRepo.get(..., strict_snapshot=True)` 抛 `SnapshotIncomplete`。
- `Calculation.publishable` 要求 `input_snapshot == "complete"` 且 `not invalidated` 且 `not historical`。
- **测试**：`regression/test_phase11_snapshot.py`。

### 7.3 复核是"事件序列"，不是"一个状态"

`Review` 增加 `seq`：任务内按 `(claim_id)` 稳定递增，写入时在事务内取号
（`ReviewRepo.next_seq`），排序一律 `ORDER BY seq, rowid`，**不依赖时间戳**。

- `review_id = hash(task, claim, seq, basis_hash)`；
- 同一 `idem_key` + 同内容 → 重放同一事件（`ReviewOutcome.replayed=True`）；
- 不同 `idem_key`（或未给）→ 新增事件，即使决定相同；
- 发布只认**最新一条**事件（`gates.latest_decision`）："历史上有过 accept"不算通过。

### 7.4 历史快照是独立通道，不是放宽版门禁

`run_calc_historical(..., reason=...)` 产出 `Calculation.historical=True`，
`can_use_in_calc_historical` **允许** `superseded`，但**仍禁止** rejected / 无证据 / 无数值 /
派生值 / 未确认 / 歧义。历史值只用于对比，`publishable` 恒为 `False`。

---

## 8. Phase 2B 增量

### 8.1 `Claim.metric_code`：结论按指标归位

结论不再是一段"什么都说了"的文本，而是一条指标一条结论：

```python
Metric(metric_code, spec_code, name, fact_codes, emphasis)
claim.metric_code in {"M-OCF-PROFIT", "M-ASSET-GROWTH", "M-REVENUE-YOY"}
```

同 metric 的新结论用 `claim.superseded_by` 指向旧结论；不同 metric 互不覆盖，
因此"只拒绝一项"在数据上是成立的（旧结论标 `superseded`，新结论 `pending`）。

### 8.2 `Review.source`：来源是结构字段，不是字符串约定

`Review` 新增 `source`（`ReviewSource`），`is_human` 只看 `source == "human"`。
`reviewer` 保留为自由文本审计标签，**不再**用 `reviewer` 前缀推断来源
（历史 `rule:phase2a` 由迁移回填）。v3 之前没有来源的事件一律 `unknown`，保守不放行。

### 8.3 `ReportSnapshot`：发布快照

```
snapshot_id  task_id  kind(draft|formal)  task_version  digest
included[]   excluded[]  documents[]  review_sources[]
status(prepared|published|conflict|superseded)  file_path  created_at  published_at
```

`included[]` 里每条带 `claim_id / metric_code / text / basis / review_id / review_seq /
review_source / reviewer / decision / refs[]`——即"当时到底包含了什么、凭哪次复核"。

### 8.4 `FactCandidate`：待处理候选

重复抽取与人工决定冲突时**不改**事实，只记一条候选：
`candidate_id / fact_id / doc_id / field_code / candidate_value / candidate_raw / reason / status`。
它不是一个隐式的"新修订"，人是必须显式处理的。

### 8.5 `Assumption`：分析假设

`assumption_id / fact_id / base_revision / base_value / assumed_value / reason / author`。
假设**不覆盖**披露事实、不进入正式计算与导出；它在事实视图里单独一栏显示。

## 2026-11-08 比较口径增量（comparison-v1）

两时点增减披露以当前观察时点组成 FactKey，修订携带不可变 ComparisonBasis：current_at/base_at、三列原始表头及列序号。该对象不含金额；来源是解析表头。schema v5 仅为 fact_revision 添加可空 comparison_json；旧行留 NULL，不推断补齐，不改变旧ID和修订哈希。非空比较元数据参与 revision_hash。当前注册字段为 total_assets_yoy，不按字段后缀猜测其他指标。

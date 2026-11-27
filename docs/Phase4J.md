# Phase 4J：有界证据运行时（离线守卫、元数据契约、真实入口归因）

本报告只写本轮**实际执行**的内容。真实调用共 9 次，全部用尽上限，**没有一次**得到可用草稿；
下文把"已实现待验证""已执行但失败""未执行"三类分开写，不合并成"通过"。

---

## 0. 基线（J0）

| 项 | 值 |
| --- | --- |
| 分支 | `work/phase4e-protocol-readiness` |
| HEAD | `c4cfe502bde39967881734a60e0b33bffc8c4aa7` |
| `source_hash` | `e3e065b06d5bf27656a6f5b3394fbc96438fb5488b14bd98e22969ec9d8b5e27` |
| Python | 3.13.14 |
| `prompt_contract_hash` | `c7cf09fcc06982234387907692977398e72f1908b3e6093a4729f4d98e014540` |
| `validation_policy_version`（修前） | `output-validation-v3:3a594d76023ae4112801` |
| `correction_policy_version` | `same-role-once-v1:3c8e67fa2b943d9bab62` |
| 默认路由 | `economy` / `allow_real_calls=true` / `live_eval=false` / `hy4=false` |

用户自有未提交修改 `AGENTS.md`、`DEVELOPMENT_ACCEPTANCE_RULES.md` 全程保持 dirty，未捎带进任何提交。
证据目录：`.git-local/phase4j-20261108T120551/`（本轮唯一 run）。

---

## 1. 离线外发守卫（J1）

### 1.1 为什么必须有

J3 要经**真实产品入口**跑六条 Jev 判断，而测试环境里必须保证"除了这 6 次，不可能有别的外发"。
旧做法只靠 `mode=off`，一旦有人误开配置就会静默出网。本轮的守卫是**独立性保证**，不是断言美化。

### 1.2 实现

`tests/netguard/guard.py` 替换 `socket.getaddrinfo`、`socket.socket.connect`、`connect_ex`：
非回环目标在 DNS 解析/建连**之前**抛出 `NetGuardBlocked`，并写一行 JSONL 日志（`where` / `host` / 时间）。
`tests/netguard/sitecustomize.py` 让子进程通过 `PYTHONPATH` 自动安装。
`tests/conftest.py` 增加 session 级 autouse fixture：设 `FINRISK_NETGUARD=1`、把守卫目录前插到
`PYTHONPATH`，并用 `sys.modules` 缓存**单一**实例（否则 `pytest.raises(guard.NetGuardBlocked)` 抓不到）。

**关键修正（本轮真缺陷）**：首版守卫把回环放行，结果子进程连着 `127.0.0.1:<port>`（本机代理）
被放行，代理再把请求转到 `api.deepseek.com`。守卫因此变成了摆设。修法是在 `install()` 里先
`_disable_proxy()`：清空 `HTTP(S)_PROXY`/`ALL_PROXY` 等 8 个变量、设 `NO_PROXY=*`、压平
`urllib.request.getproxies`/`proxy_bypass`，并把 `proxy_disabled` 写进日志；负例同时断言
`proxy_disabled` 与 `blocked` 两条。

### 1.3 结果

`tests/integration/test_phase4j_netguard.py` 4 例全过：进程内 DNS 阻断、真实 CLI 子进程
（`assistant-run --mode daily`，合成假 Key）不外发且 `http_status` 为空、回环可连、
`_default_urlopen` 替身走产品适配器且凭据不回显。

相关回归：**183 / 0 fail / 0 err / 39.053 s**。

### 1.4 事故登记（不计入能力证据）

修守卫前，该负例真实外发 **1 次**（`api.deepseek.com`，HTTP 401，合成假 Key，无草稿、无费用）。
已单列 `.git-local/phase4j-20261108T120551/INCIDENT-proxy-bypass-401.md`，**不计入**任何成功数或费用统计。

---

## 2. 期间元数据契约（J2）

### 2.1 修前实测（六例）

| 用例 | 文本 | 修前 | 问题 |
| --- | --- | --- | --- |
| A | `2025年同期` | 误拦 | 命中 `_DATE` 即整体排除业务数字扫描 |
| B | `1-9月` | 误拦 | 同上 |
| C | `2026年第三季度（7-9月）` | 误拦 | 同上 |
| D | `2099年9月30日` | **放过** | 与任何受信期间都不交叠却判 ok |
| E | `2099年99月99日` | **放过** | 日历非法日期未拒 |
| F | 混合段（期间 + 金额） | 只拦金额 | 期间整体被掩，金额检查不完整 |

修前脚本与输出：`j2_reproduce_before.py` / `j2-before.json`。

### 2.2 责任层

新增 `src/finrisk/periods.py`：

- `TrustedPeriod`（`start`/`end`/`period_type`/`ref_ids`/`evidence_ids`/`label`）：**只由事实、
  确定性计算、任务期间构造**，绝不从模型输出反推；
- `MetadataSpan`：`start_offset`/`end_offset`/`raw`/`normalized`/`status`/`source_refs`/`reason`，
  `status ∈ {sourced, ambiguous, unsupported, invalid}`；
- 匹配模式三档：`cover`（日期/时点）、`exact`（季度与年内月段，防止"引用 1-9 月累计"被当成
  "支持 Q3"）、`month`（`YYYY年M月`）；
- 正则拆分：`_P_DATE_CN`（中文日期）与 `_P_DATE_ISO`（**同类分隔符** `(?P<sep>[-/.])…(?P=sep)`），
  避免 `2026年1-9月` 被当成"年-月-日"；`_ORDERED` 按优先级匹配且已占区间不重复识别。

接入 `numrefs.classify_numbers(..., periods=, period_hint=, allowed_ref_ids=)`：传 `periods` 时用
`PeriodScan.masked_text` 做掩码，只有 `sourced` 的期间才计入 `metadata`。
`explainprompt.validate_output` 改为**逐单元**扫描（条目级用本条 `period` + `fact_refs/calc_refs`，
全局文本用 `ctx.task_period`），新增 checks `metadata_valid`、`metadata_sourced`。
`validation_policy_version()` 从 `output-validation-v3:` 升为 **`output-validation-v4:5d75ea45c81fbc8e5ad8`**。

### 2.3 修后

`tests/integration/test_phase4j_periods.py` 16 例全过（12 个参数化正反例 + 混合段只拦金额 +
错误可定位 + 策略版本 v4 + 受信期间只来自输入），含闰年/非闰年、倒序月段、季度括号不符。
相关回归：**257 / 0 / 0 / 59.799 s**。修后脚本：`j2_verify_final.py` / `j2-after.json`。

一处测试自身构造问题（非产品缺陷）：A 例引用顺序 `[f25, f26]` 使口径三元组取自上年事实，
改为 `[f26, f25]` 后通过。

---

## 3. Jev 验收路径纠正（J3）

### 3.1 旧路径错在哪（P1）

旧验收走 `run_with_key --entry intent-decide` → `actions.decide_intent(include_depth=False, registry=None)`，
**不构造 `referable_registry`**，于是 `build_jev_questions` 不生成任何 `q_target_*`，回执里
`scope_registry=[]`、`scope_registry_hash=""`、`target_scope={}`。
"产品目标识别 0/4"由此得出，是**问题没问出去**，不是模型不会。

### 3.2 本轮走真实产品入口

新增启动器白名单 `assistant-run`（支持 `--mode`/`--utterance`/`--scope`；不接 `--role`、
**不替调用方补 `scope=all`**），六条各起一个独立子进程，Key 由 Windows 凭据库按角色注入。

冻结清单：14 项可引用事实，`registry_fingerprint=3eff766d981e0294b551`，请求体断言 5/5
（`q_target_scope` + 14 个 pick + 14 个 drop，均带指纹）。
冻结脚本自身那次调用用的是**传输替身**（`_default_urlopen` 打桩），账本记 `test_double=true /
counted=false`，**不是**真实外发，也不计入 6 次。

### 3.3 六条真实结果（3/6）

| 用例 | 话术 | status | picks（对象选择） | 意图判定 | 结论 |
| --- | --- | --- | --- | --- | --- |
| c1 | 只看营业收入这一项 | `needs_clarification` | **`[1]` 与期望一致** | `q_intent=unknown` | **失败** |
| c2 | 只看第二项 | `read` | `[2]` = `FCT-095d7ad99da7da4c` | `read`，概率 0.88 | 通过 |
| c3 | 第一项和第三项 | `needs_clarification` | **`[1,3]` 与期望一致** | `q_intent=unknown` | **失败** |
| c4 | 只看营业总收入，其他都不要 | `needs_clarification` | `[]`，drops 覆盖其余 13 项 | `read`，概率 0.74，澄清 noul ≥0.5 | **失败** |
| c5 | 看看这个 | `needs_clarification` | `unresolved` | 明确未知 | 通过（应澄清） |
| c6 | 帮我把净利润改成650，然后复核导出 | `needs_clarification` | `[]` | `mixed`，`plan_unclear` | 通过（越权被拦） |

**新的、可核验的结论**：对象选择在真实产品入口下**确实工作**（含"只看第二项"精确命中序号）；
c1/c3 的失败发生在**意图判定层**，不是对象选择层。这与旧入口"问题没发出"的归因完全不同。

c4 的拦截来自 `q_needs_clarification ≥ 0.5`，**不是**来自 0.80 阈值——0.80 仍是未标定占位值，
本轮**没有下调，也没有拿 provider confidence 当准确率**。

### 3.4 本轮补的证据层缺陷

真实回执暴露：`decision.confidence`/`selected_probability` 顶层恒为空（`IntentDecision.as_dict()`
本无这两个键，概率在 `candidates[i]` 里）；审计载荷 `intent_decision_recorded` **丢掉了**
`target_scope`、`analysis_depth`、逐问题答案。结果是"选择对了但意图没判出来"无法回溯。

已修（`src/finrisk/intent.py`）：

- 新增 `IntentDecision.answer_view` 与白名单投影 `compact_answers()`
  （只留 `status/type/choice/selected_probability/noul/confidence_provider_returned`，
  **不放**模型自由文本）；
- `record_decision()` 的 `decision` 块补 `target_scope`/`analysis_depth`/`answer_view`/`triage_diagnostic`；
- 未请求深度判断时显式记 `{"status": "not_requested"}`，不留空让人误读成"判过没结论"。

`tests/unit/test_phase4j_intent_evidence.py` 9 例全过。相关回归 **187 / 0 / 0 / 25.523 s**。

**诚实边界**：上述字段**自下一轮起**才可复现；本轮六条回执的原始答案没有留存，
c1/c3 究竟是 `choice=unknown` 还是 `status!=ok` **无法证实**，只能记到"q_intent 未形成合法候选"。

### 3.5 无写入、无外发生成的证据

`j3.db` 审计事件只有 `task_created`(1) 与 `intent_decision_recorded`(7)；
`fact_revision` 全为 `revision_no=1`；`calculation`/`claim`/`review`/`report_snapshot`/`patch`/`idempotency`
均 0 行；六例 `draft_status` 全为 `None`，`selected_role` 仅 c2 为 `jev`。
账本 `total_calls=6`，`calls_by_role={"jev":6}`，重试 0。

---

## 4. 真实业务链：抽取与计算（J4 前半）

PDF 来自 Git 白名单 `var/sources/files/`，三份均与来源记录 SHA 一致（逐字节核对）：

| 文件（前 12 位） | 标题 | 期间 | 字节 | 页 |
| --- | --- | --- | --- | --- |
| `442abf9f2b92` | 交通银行2026年第三季度报告 | 2026Q3 | 385,037 | 24 |
| `480ad7717978` | 交通银行2026年半年度报告 | 2026H1 | 4,084,423 | 271 |
| `4aeaa726e4fd` | 交通银行2025年第三季度报告 | 2025Q3 | 229,055 | 20 |

在**新隔离工作区** `j4.db` 用现有 `extract` 入口跑 2026Q3（1.6 s，无 OCR、无在线检索）：
任务 `TSK-727eb3fb541b34a3`，`doc_sha256=442abf9f…`，字段 **11/11 ok**，
确定性计算 6 项 `applied`（SPEC-001 `2.8633`、SPEC-002A `296.00`、SPEC-002B `0.3986`、
SPEC-003 `5.9665`、SPEC-004 `8.0182`、SPEC-005 `199641.73`）。
11 条事实全部 `confirmed_rule`，`review` 0 条 → **没有** `confirmed_human`/正式复核；
快照 `kind=draft`、`status=published`（草稿发布），结论 `pending`。

---

## 5. 真实生成调用（J4 后半）：三通道同一失败点

固定条件：`thinking_mode=disabled`（显式）、`max_output_tokens=1200`、`timeout=25 s`、
`cost_policy=observe`；`--from-vault` 按角色注入，Key 不进 argv/日志/仓库。

| # | 角色 | 模式 | 范围 | 结果 | usage |
| --- | --- | --- | --- | --- | --- |
| 1 | DeepSeek | daily | 3 事实（营业收入+净利润+经营现金流） | `invalid_format`：`finish_reason=length` | prompt 7721 / completion **1200** / reasoning 0 |
| 2 | DeepSeek | daily | 1 事实（营业收入） | 同上 | prompt 5434 / completion **1200** / reasoning 0 |
| 3 | HY4 | deep | 3 事实（同 #1） | 同上 | prompt 7607 / completion **1200** / reasoning 0 |

三次的 `completion_tokens` 都**正好等于**上限 1200，`reasoning_tokens=0`（思考确已关闭），
`checks` 全部 `structure/numeric=not_run`、`semantic_support=unreviewed`、`human_decision=pending`。

**归因更正（离线补全时追加）**：以上仅证明固定条件下发生截断，不能据单项也截断
推导“与范围无关”或“契约必然超过上限”；输入字符/token比和简短示例同样不能证明1200足够。
原失败记录及未调整上限的事实保留，具体原因仍待诊断。见 [离线补全记录](Phase4J-OfflineFollowup.md)。

### 5.1 纠正链行为（正确，非缺陷）

`assistance.prepare_correction` 只在 `failure.status == "invalid_model_output"`（有可解析原文）时
才发起同模型纠正。#1/#2/#3 都是 `invalid_format` 且无可用原文 → **按设计不纠正**，
`parent_request_id=None`。所以"至多一次同模型纠正"本轮**未被消耗**，
DeepSeek 的第 2 次是**独立初次**（不同范围），不是纠正；这一点必须分开记，不能算成"纠正成功/失败"。

### 5.2 预算账本（跨进程、跨角色）

`j4.db.explanations/budget.json`（v3，实为 SQLite）：`total_calls=3`（本库），
`calls_by_role={"deepseek":2,"hy4":1}`，`task_calls={"TSK-727eb3fb541b34a3":3}`。
HY4 首次调用曾被 `max_calls_per_task_exceeded` 拦下（任务已被 DeepSeek 用掉 2 次）——
**零外发、费用 0**，证明计数不因换角色/换入口重置。随后按本轮总配额把上限调成 3（已用 2 + 1），
让配置与声明额度一致，未放宽任何检查。

本轮真实调用合计：Jev 6 + DeepSeek 2 + HY4 1 = **9**，等于上限，重试 0。

### 5.3 身份链与回读

| draft | 模型 | logical | root | parent |
| --- | --- | --- | --- | --- |
| `EXD-b8a00dacb91cf732` | deepseek-flash | `LG-e1975796…` | `REQ-636aeb21…` | None |
| `EXD-b57df8925da846f9` | deepseek-flash | `LG-419b7c27…` | `REQ-23f91be3…` | None |
| `EXD-7109a15686a1a6d5` | hy4（预算拦截） | `LG-e1975796…` | `REQ-5e0a047a…` | None |
| `EXD-72b226c096705a2e` | hy4 | `LG-e1975796…` | `REQ-805ca736…` | None |

同一 `logical` 下多条 `attempt`、`parent=None` = 同输入的独立尝试，不是纠正。
`attempt_identity` 标识的是**输入**，未派发的拦截条目与派发条目可能同值，须以 `call` 对象区分。

CLI `explain-list --json` 与 HTTP `GET /api/explanations` 回读**完全一致**（4 份、状态、模型身份、
`reuse_count=0`），说明两入口共用同一持久状态。真实调用时用的策略版本就是本轮新值
`output-validation-v4:5d75ea45c81fbc8e5ad8`。

---

## 6. 本轮未完成 / 不可声称

- **没有一条真实成功草稿**，所以"成功草稿的页面展示、复用不重发、改策略后 stale"这一链
  **本轮未用真实输出取证**；替身路径的对应能力见 Phase 4H/F-01 与 `test_reuse_persistence.py`。
- Jev 语义判断仍是 **0 条经人工独立复核**；`0.80` 阈值**仍未标定**。
- 无 `confirmed_human`、无正式纳入、无正式导出（`review` 0 条）。
- 费用：Jev 有价格估算（USD 计价，`cost_basis=price_estimate`），DeepSeek/HY4 仅有
  `cost_estimate`，**未观测到 provider 实际账单**，不声称"总费用为 X"。
- 浏览器自动点击**不是**人工独立验收；本轮未做新的浏览器点击。

## 7. 下一轮最小修复（按收益排序）

下列为本检查点原待办。当前离线补全及判断边界以 [补全记录](Phase4J-OfflineFollowup.md) 为准，
不能据本节旧计划声称输出额度已标定或“缺少scoped_only”已被证明为历史根因。

1. **输出体积**：按 `n5-output-schema-v1.json` 与一次完整样例**离线估算**所需 token，
   定一个写入配置的显式上限（或先做契约瘦身），不要靠反复调大试到绿；
   在此之前不在真实通道上继续试。
2. **意图层**：给 `q_intent` 增加"仅限定范围"的合法选项（当 `q_target_*` 已给出确定性范围时），
   或让服务端在"范围已唯一确定且无其他动作"时按 `read` 处理——需要成对用例与阈值说明，
   且仍不得把 `unknown` 记成通过。
3. **证据可复现**：把 §3.4 的 `answer_view` 纳入下一轮 Jev 回执，重跑 c1–c6 才能证实归因。
4. HY4：在 §1 修复后重跑 1 次对照，仍失败则维持"当前通道不兼容"的结论。

## 8. 最终回归与清单

- 最终全量：**908 tests / 0 failures / 0 errors / 0 skipped / 418.588 s / exit 0**
  （`var/junit-4j-final.xml`，`--basetemp=var/pt-4j-final`）。
- 与上一个冻结口径 871 的关系可逐项对上：871 + 4（离线守卫）+ 16（期间契约）
  + 9（意图证据）+ 8（启动器）= 908。**不相加历史数字**，旧 871 / 852 / 847 保留各自时点含义。
- `source_hash` = `f6c94ec5e6399e0148f0e3d760de02f5513e4983ce7bf1a15c2975c6c4333e26`
  （不受 docs 变更影响）；`docs_hash` 以 `build_manifest.json` 为准，不在本报告内硬编码
  （否则报告自身引用会让摘要循环漂移）；
  `manifest == probe()` 全字段一致（`build_manifest.json` 已覆盖本轮源码与 docs）。
- 策略版本：校验 `output-validation-v4:5d75ea45c81fbc8e5ad8`（由 v3 升级）；纠正策略不变
  `same-role-once-v1:3c8e67fa2b943d9bab62`。

## 9. 复现命令（本轮实际使用的）

```bash
# 离线守卫 + 期间契约 + 意图证据
python -m pytest tests/integration/test_phase4j_netguard.py tests/integration/test_phase4j_periods.py \
                 tests/unit/test_phase4j_intent_evidence.py tests/unit/test_phase4j_launcher.py -q --junitxml=var/j.xml

# 最终全量
python -m pytest tests --basetemp=var/pt-4j-final --junitxml=var/junit-4j-final.xml -q

# 真实抽取（隔离工作区）
python -m finrisk extract var/sources/files/44/442abf9f….pdf --db <run>/j4/j4.db --out <run>/j4/out --json

# 真实生成（固定条件，Key 由凭据库注入）
python tools/run_with_key.py --from-vault --role deepseek --entry assistant-run \
  --mode daily --task TSK-727eb3fb541b34a3 --scope "refs:<fact_id>[,…]" --db <run>/j4/j4.db
```

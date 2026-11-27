# Phase 3A：发布资格隔离 + 意图契约收紧 + T6 本地工作台

> 本轮只改 `D:\Financial Agent\dev\finrisk\`。没有接模型、没有联网取数、没有启 RAG、
> 没有做 OCR/多版式/多租户/平台迁移/公网发布。下面每一条"已通过"都对应一条可重跑的命令。

版本：`0.3.0-phase3a`，schema `v4`。

---

## 1. 一句话结论

**能声称**：在本地样例上，`导入 → 抽取 → 计算 → 原子结论 → 人工确认/纠正/拒绝 → 重算 →
复核 → 发布快照导出` 这条链路，**在真实浏览器页面里**跑通；正常/演练工作区的发布资格已分开；
意图契约的"最小化/脱敏/截断/混合意图/评测门槛"已按语义修正，且默认关闭、零网络请求。

**不能声称**：完整产品已完成、HY4 已接入、RAG 已启用、平台可迁移、通用抽取准确率已证明、
存在真实人工独立验收。

---

## 2. 实际变更文件

| 文件 | 变更 |
|---|---|
| `src/finrisk/enums.py` | 新增 `WorkspaceMode(normal|drill)`、`ReportQualification(draft|formal|drill)` |
| `src/finrisk/errors.py` | 新增 `WorkspaceModeMismatch` |
| `src/finrisk/store/schema.sql` | v4：新增 `workspace_meta`；`report_snapshot.workspace_mode` |
| `src/finrisk/store/db.py` | `SCHEMA_VERSION="4"`；`_upgrade_to_v4()`（旧库按 `normal` 迁移并写 `mode_note`）；`Store._init_mode()`（建库时登记、之后只读、请求不一致即拒）；`Store.meta()/is_drill` |
| `src/finrisk/gates.py` | `PUBLISH_REVIEW_SOURCES` 由常量改为 **按模式取**：`normal=(human,)`、`drill=(human,test)`；未知模式按 `normal` 处理 |
| `src/finrisk/service.py` | `Workspace(requested_mode=…)`；`mode_label`、`ui_review_source`（正常库→human，演练库→test）；写 `source` 时校验"本工作区可接受的来源" |
| `src/finrisk/report.py` | `prepare(expect_digest=, expect_version=)`：预览摘要/版本不匹配即拒；产物按 `(kind, mode)` 定资格；演练产物标题与文件名显式标注（`-drill`） |
| `src/finrisk/actions.py`（新） | 写操作的**唯一实现**：确认/修改/拒绝/重算/复核/导出；CLI 与工作台都调它 |
| `src/finrisk/api.py`（新） | 只读视图的唯一实现 + 能力矩阵 + 受控文件引用；**不含任何写函数** |
| `src/finrisk/cli.py` | 六个写命令改为调 `actions`；新增 `serve`；`extract/initdb` 增 `--mode`；`export` 增 `--expect-digest/--expect-version`；`reports` 输出资格与模式 |
| `src/finrisk/intent.py` | `Redactor`（跨字段共享占位符空间）、`minimize()` 增加 `anchor/truncation/degraded/redaction`、`SubIntent` 与 `ambiguous`、`confidence_kind`、`THRESHOLD_STATUS/NOTE`；`_cut()` 截断记账修正 |
| `src/finrisk/intent_eval.py`（新） | 五维分评、子任务召回、零事件上界、`activation_readiness()` |
| `src/finrisk/web/`（新） | `server.py`（回环 HTTP + 令牌/同源/JSON 保护 + 受控文件服务）、`__main__.py`、`static/{index.html,app.js,app.css}` |
| `tools/cdp.py`（新） | 最小 CDP 客户端（标准库 WebSocket），用于真实浏览器检查 |
| `tools/phase3a_browser_check.py`（新） | A–R 的浏览器驱动与截图 |
| `tools/phase3a_gap_probe.py` | 三处边界的修复前/后探针 |
| `tests/cli/test_phase3a_workspace.py`（新） | 8 条工作区边界回归（真实 CLI） |
| `tests/integration/test_web_workbench.py`（新） | 15 条 HTTP 级回归 |
| `tests/unit/test_intent_contract.py` / `test_intent_eval.py` | 新增脱敏/截断/混合/阈值/五维断言 |
| `docs/IntentDecision.md` | 修正"不含金额"的错误说法；新增占位符、截断、混合、评测五维、阈值未标定 |
| `docs/screenshots/` | 15 张真实浏览器截图 + `browser_check.json` |

---

## 3. 旧错映射（本轮范围）

| 规则 | 本轮的具体风险 | 责任层 | 入口约束 | 正例 / 反例证据 |
|---|---|---|---|---|
| R01 模型决断、代码守界 | 把"意图判断"写成"已执行"；把页面按钮当成授权 | 代码（`plan_operations`/服务层） | 模型输出只到 `IntentDecision`；写操作必经 `Workspace` 校验 | 正：`test_write_kinds_are_proposals_requiring_a_human`；反：`test_review_decision_cannot_be_expressed_here` |
| R02 先定读写范围 | 用 `--source`、表单字段临时切模式；加 force/skip 旁路 | 配置层（建库时登记）+ 服务层 | 模式只能建库时定；`review --source` 是闭集 `{human,test}`，且正常库拒 test | 正：`test_normal_workspace_human_review_still_unlocks_formal_report`；反：`test_normal_workspace_refuses_script_review`、`test_mode_cannot_be_switched_by_a_request` |
| R03 混合任务逐项完成 | 要么把多意图一律当歧义（用户重说），要么做一半漏一半 | 契约（`SubIntent` + 整组校验） | 越界任一条 → 整组不提案 | 正：`test_explicit_sub_intents_keep_order_and_dependencies`；反：`test_one_bad_sub_intent_voids_the_whole_group` |
| R04 事实事件保留角色/来源/更正关系 | 人工改写值被当"原文已验证"；脱敏把 600/650 抹成同一个符号 | 数据层（`origin/flags`）+ 契约（占位符） | `raw_mismatch` 阻断正式报告；占位符稳定可区分 | 正：`test_redaction_keeps_distinct_values_distinct`；反：`test_c_confirm_revise_reject_keep_original_text`（改值后 `raw_mismatch`） |
| R06 条件三次验证 | 把"页面显示 OK"当"条件满足"；导出不重读状态 | 报告层（`plan→prepare→commit` 重算） | 提交前重算 `digest` 与 `task_version` | 正：`test_p_commit_after_state_change_refuses_to_publish`；反：`test_export_preview_digest_binds_the_export` |
| R07 局部修改只影响必要依赖 | 改一条事实把无关指标也弄失效；或反过来不失效 | `deps.py` 闭包 | 失效只按引用闭包传播 | 正/反：`test_d_change_invalidates_dependent_calcs_claims_reviews`、`test_e_unrelated_metrics_keep_their_reviews` |
| R08–R11（视图/状态/导出同源） | 页面另算一套数字；解析 CLI 字符串当业务真值 | 视图层（`api.py` 单一实现） | CLI 与页面都调 `api.py`；页面不重算 | 正：`test_reading_does_not_change_version_or_review`；反：页面里没有任何计算公式（代码审查 + `app.js` 无算术） |
| R12 "已完成"对应实际动作 | 用按钮存在/HTTP 200 冒充业务完成 | 交付措辞 | 每条"通过"都附命令或截图 | 本文件的 §5 与 §10 |
| R15 版本链 | 修复版本、测试对象、演示产物对不上 | 构建（`build_manifest.json`） | 产物含 `task_id/快照/版本/摘要` | `docs/screenshots/browser_check.json` + 导出 md 头部 |
| R16 真值独立于产品 | 测试用产品输出当预期值 | 测试侧 | 预期值只在测试文件里；正式命令不读 `tests/fixtures` | `tests/cli/*` 只断言固定常量与结构 |
| R17 正例/反例/组合 | 只测"能通过"，不测"该拒绝" | 测试侧 | 每个边界都有反例 | `test_phase3a_workspace.py` 每条都有正/反 |
| R18–R19（真实入口/受控注入） | 只测服务层不测入口 | 测试侧 | CLI 用 subprocess，页面用真实浏览器 | `tests/cli`（subprocess）+ `tools/phase3a_browser_check.py` |
| R20 先定真值再分维度 | "全部 unknown" 也当通过；`executable=False` 当判对 | 评测层（`intent_eval`） | 五维分开统计，dangerous 误判即使被拦也计入 | `test_blocked_dangerous_write_still_counts_as_model_error` |
| R22 硬规格由代码检查 | 阈值 0.80 被当成标定值 | 契约 | `THRESHOLD_STATUS="uncalibrated_placeholder"`；`confidence_kind != probability` 不比较 | `test_threshold_is_declared_uncalibrated`、`test_non_probability_confidence_is_not_compared_to_the_threshold` |
| R23 可打开可回查 | 只有 CLI，没有可打开的入口 | 入口层 | 工作台可启动、产物落盘可打开 | §5 浏览器检查 23/23 |
| R24 首错定位到责任层 | 修表面（隐藏按钮）不改服务端 | 服务层 + 页面 | 页面只发请求，判定在服务端 | `test_write_without_token_is_refused` 等 3 条请求保护 |

---

## 4. 三处边界：修复前 → 修复后

复现脚本：`tools/phase3a_gap_probe.py`。
修复前输出：`docs/phase3a_gap_probe_before.txt`；修复后：`docs/phase3a_gap_probe_after.txt`。

### 4.1 发布资格：`test` 事件不能再签"正式核验报告"

| | 修复前 | 修复后 |
|---|---|---|
| 普通库 | `review --source test` → `export formal` 得到 `included=1`、首行 `# 正式核验报告` | 普通库直接拒：`正常工作区，不接受 source=test`（退出码 3），`reviews.total=0` |
| 模式选择 | 没有 `--mode`，测试与正式共用一条资格 | `--mode normal|drill`，**建库时**写进 `workspace_meta`；对已有库传不一致的模式 → 退出码 3 |
| 演练库 | —— | 允许 `source=test`，但产物首行 `# 演练核验样例（非正式核验报告）`、`qualification=drill`、文件名带 `-drill` |
| 门禁 | `PUBLISH_REVIEW_SOURCES = ("human","test")` | `publish_review_sources(mode)`：`normal→(human,)`、`drill→(human,test)`；模式读不出来按 `normal` |

**没有加任何 `--force/--skip/--allow-test` 旁路**；测试仍能走完整发布流程，但产物只能是演练样例。

### 4.2 意图上下文：最小化 ≠ 脱敏 ≠ 语义保留

| 检查 | 修复前 | 修复后 |
|---|---|---|
| 原话/近轮里的数字 | 原样发送（`74262`、`90000`、`215653`） | 换成 `¤1/¤2/¤3`，`redaction_map()` 只在本地 |
| "不是600，是650" | `不是·，是·`（关系丢失） | `不是¤1，是¤2`（两个符号，关系保留） |
| 同值不同写法（74262 / 74,262） | —— | 都用 `¤1`（不制造假差异）；跨字段共享同一编号空间 |
| 年份/日期/序号/单位 | —— | 原样保留（`2026年9月30日`、`第2项`、`%`、`个百分点`） |
| 超长原话的末尾否定 | 直接截断，`不要修改正式数据` 被切掉，且无记录 | 保留尾部，返回 `truncation[{field,original_chars,kept_chars,reason,tail_preserved}]` + `degraded` |
| 近轮预算 | 静默丢轮 | `degraded` 写明"更早的 N 轮未发送"及风险 |

文档同步修正：`docs/IntentDecision.md` §3.2 明确写了"上一版'不含金额'的说法是错的"。

### 4.3 评测门槛与混合意图

| 检查 | 修复前 | 修复后 |
|---|---|---|
| 模型判错 vs 代码拦 | 只有 `executable=False`，无分维统计 | `intent_eval.evaluate()`：`model / code / task / gates / cost / versions` 分开；被拦下的危险写提案仍计入 `dangerous_write_misjudgement` |
| 混合任务 | 两个明确子任务 → `steps=0`，"先澄清" | `SubIntent(order, depends_on, refs)` → 有序提案（`explain#1 → read#2`），仍 `executable=False`；任一条越界 → 整组 0 提案 |
| 多互斥候选 | 也叫 `mixed` | 改称 `ambiguous`：不提案，提示"先澄清" |
| 阈值 | `0.80` 无说明 | `THRESHOLD_STATUS="uncalibrated_placeholder"`；非概率分数不与阈值比较 |
| 零错误 | —— | `zero_error_upper_bound_95 = 3/n`（注明为近似）+ 分母说明 |

---

## 5. 实际执行结果（可重跑）

```bash
# 全量测试
.venv/Scripts/python.exe -m pytest --basetemp=var/pt-all
# → 320 passed in 102.41s

# 自检（不构成人工验收）
.venv/Scripts/python.exe -m finrisk.cli smoke
# → 13/13 通过（自检，不含真实人工复核）

# 三处边界的修复前/后
.venv/Scripts/python.exe tools/phase3a_gap_probe.py --out docs/phase3a_gap_probe_after.txt

# 真实浏览器（Chrome headless + CDP）
.venv/Scripts/python.exe tools/phase3a_browser_check.py --out docs/screenshots
# → 浏览器检查：23/23 通过
```

测试构成（`pytest --co` 口径）：

| 目录 | 数量 | 说明 |
|---|---|---|
| `tests/unit` | 131 | 含本轮新增的脱敏/截断/混合/阈值/五维评测 |
| `tests/case` | 40 | Phase 1 用例 |
| `tests/integration` | 44 | 含 `test_web_workbench.py` 15 条 |
| `tests/property` | 5 | hypothesis |
| `tests/regression` | 67 | Phase 1.1 / 2A / 2B |
| `tests/cli` | 33 | 全部 subprocess 调 CLI；含 `test_phase3a_workspace.py` 8 条 |
| 合计 | **320** | |

**不要用 320 这个数字论证"关键旧错没复发"**——真正对应的是 §4 的三张表和 §7 的场景表。

---

## 6. T6 工作台：结构与"一套业务规则"

```
浏览器 ──HTTP──> web/server.py ──> api.py（只读视图）
                              └──> actions.py（写操作） ──> service.py / report.py
CLI ──────────────────────────> （同一对 api/actions）
```

- 页面**没有任何业务计算**：结果、状态、依据摘要、排除原因全部来自接口；
- 页面**没有模型入口**：没有"用自然语言改这条"的输入框，也没有隐藏的调用开关；
- 写接口在服务端重新校验：`expect_version`（任务版本）、`expect_basis`（结论依据摘要）、
  `expect_digest`（导出预览摘要）；
- 复核来源**不由请求决定**：`ws.ui_review_source` 按工作区模式取；演练库里点"确认"落
  `confirmed_rule`，不会写成"人工确认"；
- 原 PDF 只经**启动时登记 + 哈希比对**的文件引用读取，前端不能传路径；
- 请求保护：`X-Finrisk-Token`（页面注入的一次性令牌）+ 同源 `Origin` + `application/json`。
  这只是防"任意网页顺手改状态"，**不是身份认证**。

能力矩阵（页面如实显示）：`risk_review` 可用；`invest_research` / `wealth_edu` 标"尚不可用"，
**没有任何按钮**能产出冒充完成的结果；F2 取数标"未实现（本地导入）"；F5 模型解释标"未实现"。

---

## 7. 浏览器场景：做了什么、看到什么

`tools/phase3a_browser_check.py` 用本机 Chrome 打开 `http://127.0.0.1:<port>/`，
以脚本点击并读 DOM 校验。**这是脚本驱动的浏览器操作，不是真实用户独立验收。**

| 场景 | 结果 | 证据 |
|---|---|---|
| A 导入样例，显示真实任务与文档身份 | PASS | `02-task-imported.png`（11 条事实、`TSK-…`、sha256） |
| B 查看原文/事实/计算/结论不改状态 | PASS | `03-fact-detail.png`；元信息前后一致 |
| C 确认一条事实，回读一致 | PASS | `04-fact-confirmed.png`（演练库显示"规则确认"） |
| D 纠正一条事实，相关依赖失效 | PASS | `05-fact-revised.png`（r2、`raw_mismatch`、失效 2 个计算） |
| E 无关指标不被误伤 | PASS | `06-claims-after-edit.png`（三条结论仍在） |
| F 重算后旧接受不复活 | PASS | `07-after-recalc.png`（3 条待复核） |
| G 重新复核后才获得发布资格 | PASS | `08/09`（预览纳入 0 → 1） |
| H 接受后驳回，最新决定控制导出 | PASS | `10-after-reject.png`（纳入回到 0） |
| N 下载并打开报告 | PASS | `11-reports.png` + `formal-…-drill.md`（含演练标注/复核来源/原文片段/排除项） |
| Q 模型关闭、无外发请求 | PASS | `12-model-off.png`；`performance.getEntriesByType('resource')` 全部同源（56 个） |
| R 未实现入口不返回假结果 | PASS | `13-capability.png`（"尚不可用"、零按钮） |
| L 关掉再开，状态可恢复 | PASS | `15-reopened.png` |

未覆盖在浏览器里做的（诚实标注）：

- **I（两个页面各持旧版，旧提交被拒）**：只在 HTTP/CLI 层验证（`expect_version`/`expect_basis`/
  `expect_digest` 三条路径），没有真的开两个标签页对点；
- **J（响应丢失重试不重复写）**：CLI 层用 `--idem-key` 验证重放；页面层靠"每次渲染一个键"，
  没有做断网重试模拟；
- **M（两任务同 PDF 互不串用）**：只在 CLI 层验证；
- **P（导出期间状态变化）**：在 HTTP 层用"预览→改复核→提交"复现，浏览器里是同一路径的时间差版本。

这些缺口写在 §11，不用截图代替。

---

## 8. 启动 / 停止 / 干净会话

```bash
# 1) 演练工作区（允许脚本复核，产物标"演练"）
.venv/Scripts/python.exe -m finrisk.cli serve \
  --db var/workbench.db --mode drill \
  --sample "D:/Financial Agent/ECV2026-财报核验风险线索Agent/data/601328_2026Q3.pdf" \
  --label "样例季报 601328 2026Q3" --port 8765

# 2) 正常工作区（正式报告只认 human 复核）
.venv/Scripts/python.exe -m finrisk.cli serve \
  --db var/workbench-normal.db --mode normal \
  --sample "D:/Financial Agent/ECV2026-财报核验风险线索Agent/data/601328_2026Q3.pdf"

# 打开 http://127.0.0.1:8765/，点"导入样例"
# 停止：Ctrl+C（或用任务管理器结束该 python 进程）
```

干净会话：删掉 `var/workbench*.db` 与 `var/reports/`，重跑上面的命令。
库是单文件 SQLite（WAL），没有常驻服务、没有后台进程、没有公网监听
（`--host` 非回环直接拒绝启动）。

---

## 9. 演练工作区 vs 正常工作区

| | 正常工作区 `normal` | 演练工作区 `drill` |
|---|---|---|
| 允许的复核来源 | `human` | `human` + `test` |
| `--source test` | 拒绝（退出码 3） | 接受 |
| 页面点"确认事实" | `confirmed_human` | `confirmed_rule` |
| 页面点"接受结论" | 事件 `source=human` | 事件 `source=test` |
| 正式导出资格 | `formal` | `drill`（标题/文件名字段都标出） |
| 能否当正式核验报告 | 可以（仍需通过门禁） | **不可以** |
| 用途 | 真实作业 | 验证同一条状态机与导出路径 |

迁移：v3 及更早的库升级后一律登记为 `normal`，并在 `workspace_meta.mode_note` 写明
"模式隔离之前的库，按最严格的 normal 处理"；历史 `report_snapshot.workspace_mode='unknown'`
的产物在 `reports` 里显示 `unqualified`，**不补签**。历史 `rule:phase2a` 复核事件保留，
但来源回填为 `rule`，不构成资格。**没有删任何历史行。**

---

## 10. 提交方案 — 当前实现 — 剩余差距

| 初赛方案里的东西 | 当前实现 | 差距 |
|---|---|---|
| N1–N7 / G1–G5 共用一条链路 | N1/N3/N4/N6/N7 有实现（本地导入） | N2 取数、N5 模型解释未实现 |
| F1→F7 | F1 本地建任务、F3 质检、F4 计算、F6 结构/算术/引用、F7 复核与导出 | F2 在线取数、F5 HY4 解释 |
| T2 PDF 解析（方案写 PyMuPDF） | 自研零依赖解析器 | **实现差异已记录**，不改提交基线 |
| T6 人工复核与导出界面 | 本轮实现（本地工作台） | 无身份认证、单用户、无并发多写者 |
| 结果绑定来源 URL / 公告 ID / 页码 / 证据编号 / 输入修订 | 有（本地文档记录 sha256、页码、定位、证据 ID、修订号） | `source_url` / `announcement_id` 字段在库里但本地导入时为空 |
| RAG 复用 AI-Knowledge-Base2 | 未启用 | 语料未提供，未入库 |
| 极智平台 P1–P7 | 未接入 | 接口/额度未核验 |
| 三类入口 | `risk_review` 可用；另两类明确标"复赛计划" | 不返回假结果 |

---

## 11. 状态分项（不要合并成"已完成"）

| 项 | 状态 | 依据 |
|---|---|---|
| 页面可打开 | **是** | 15 张截图 + 浏览器检查 23/23 |
| 本地业务闭环通过 | **是（列明范围内）** | CLI 33 条 + HTTP 15 条 + 浏览器 23 条 |
| 模型已调用 | **否** | 无任何外部请求；`capability.model.enabled=False` |
| 真实人工验收 | **否** | 所有复核事件来自脚本（`test`/演练），报告均标注 |
| 完整产品通过 | **否** | 无取数、无 HY4、无 RAG、无平台、无公网 |

---

## 12. 仍未验证 / 未实现（明确缺口）

1. **真实人工独立验收**：没有第二个人按自己的判断复核过；`reviewer` 是自由文本。
2. **并发多写者**：单进程内有锁，多进程/多实例同时写同一库未验证（SQLite WAL + 版本校验
   能挡住"后写覆盖"，但没有压测）。
3. **浏览器场景 I/J/M/P 的交互版本**：只在 CLI/HTTP 层验证，没开两个标签页对点、没模拟断网重试。
4. **模型对照实验**：没有授权、没有预算、没有样本标注，`intent_eval` 只有合成用例。
5. **通用抽取准确率**：只对一份季报，且字段是列明的 11 个。
6. **在线取数**：巨潮/交易所抓取、公告 ID 与 URL 绑定未实现。
7. **身份认证 / 多租户 / 公网**：明确不做。
8. **PDF 能力**：只支持有文本层、未加密、非对象流的输入；扫描件、双栏变体、跨页表格未覆盖。

---

## 13. 下一阶段最小范围（建议）

只做一件：**把 N2 取数接成"可核验的本地缓存"**——给定公告 ID 与 URL，落盘 + 哈希 + 记录来源，
再让 F3 在"线上原件"和"本地副本"之间做一次一致性核对。仍不接模型、不做平台迁移。

如果要做模型对照，则最小范围是：**冻结模型版本与阈值 → 在验证集上标定 → 独立测试集跑一遍
`intent_eval` → 只读记录模式**，且必须先拿到调用授权与预算。

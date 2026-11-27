# 分层执行与独立审查 v2 增补 · 提审包（run-20261107T175733）

> 本文件为 `WORKBUDDY_EXECUTION_UPGRADE_V2_2026-11-07.md`（A–H）的落实交付。
> 它是**协作规约 v2 增补**的方法论升级产物，**不新增产品功能、不重做 Phase 4E、不接真实模型**。
> 父任务书身份：`WORKBUDDY_EXECUTION_UPGRADE_V2_2026-11-07.md`（sha256 见 evidence.json）；
> 承接：`WORKBUDDY_PHASE4E_PROTOCOL_READINESS_2026-11-07.md` 与 `WORKBUDDY_GIT_SUPPLEMENT_2026-11-07.md`。

## 0. 当前真实阶段与剩余工作

- **工程 / Git**：`D:/Financial Agent`（仓库非本轮新建，复用）。分支 `work/phase4e-protocol-readiness`，HEAD `c7f8f0d`，worktree **clean**（0 修改、0 未跟踪）。main `65ddbaf` 为首提交「当前实际状态导入」，明确标注 *Phase 4E 进行中、非 Phase 4D 发布版*。
- **Phase 4E 离线部分已收口**：prior 全量 **678 collected / 0 err / 0 fail / 364.77s**，`model_runtime_mode=off`，真实 provider 调用 **0**、费用 **0**（`PROVIDER_MAPPINGS` 空、`provider_contract_verified=false`）。本轮正在**重跑全量以取得当前证据**（见 §6），明确不信任历史 644（4D）/678（4E）计数当作本轮已测。
- **本轮产物**：流程证据包（本目录 3 文件）+ 对应 Git 小提交。产品源码自 `c7f8f0d` 起未变。
- **真实模型联调仍被用户决策阻塞**（见 §9 任务卡与停止点），不因本轮流程升级自动放开。

## 1. 本轮实际修改文件及用途

| 文件 | 状态 | 用途 |
|---|---|---|
| `dev/finrisk/docs/v2-execution-audit/run-20261107T175733/summary.md` | added | 本提审包主报告（阶段/任务卡/语义差异/调用链/真值/证据/未测/v2 正反例/版本约束） |
| `dev/finrisk/docs/v2-execution-audit/run-20261107T175733/changes.json` | added | 全变更路径 + sha256 + 接口/契约影响 |
| `dev/finrisk/docs/v2-execution-audit/run-20261107T175733/evidence.json` | added | 运行命令 / run_id / 退出码 / 版本 / 日志与断言位置 |

本轮**未改动任何产品源码**（`src/`、`tests/` 自 `c7f8f0d` 起未变）。上述 3 文件经一个小提交入 Git（见 §8）。

## 2. 任务卡（C，V2 模板）

> `record_state` 均为 `template_not_executed` 之外的真实状态；未知项保留 `null` 并说明，不填假 commit / 假模型版本 / 预定通过数。

```json
[
  {
    "record_state": "blocked_awaiting_user_decision",
    "task_id": "Phase4E/T7-real-jev",
    "parent_prompt": "WORKBUDDY_EXECUTION_UPGRADE_V2_2026-11-07.md",
    "parent_prompt_sha256": null,
    "git": {"base_commit": "c7f8f0d", "branch": "work/phase4e-protocol-readiness", "dirty_before": "clean"},
    "goal": "Jev 受限判断/候选问询的真实网络联调与字段精确映射核验",
    "allowed_paths": ["src/finrisk/providers.py", "src/finrisk/intent.py", "src/finrisk/routing.py", "src/finrisk/actions.py"],
    "protected_semantics": ["F01 身份隔离", "F08 失败不冒充成功", "模型无权正式写入", "HY4/Jev 角色独立预算"],
    "authorized_contract_delta": "Phase 4E/T1 已授权 Jev 线协议纠正；本轮仅按真实响应校准字段映射，不扩大授权",
    "inputs": ["FINRISK_ROLE_JEV_CREDENTIAL_ENV（仅变量名，不取密钥）", "官方 question_id map 协议", "真实响应字节"],
    "outputs": ["合法请求编码", "按 question_id 严格解码", "结构化未解决状态"],
    "entry_chain": "CLI/HTTP 意图入口→actions.decide_intent→load_role_config(JEV)→JevStateProvider→受控传输→归一化→JevIntentDecider",
    "preserved_fields": ["advisory=True / executable=False", "预算及调用审计", "工作区/任务归属"],
    "checks": {"positive": ["真实响应映射为候选 intent"], "negative": ["model 不符/缺失→拒绝", "概率和≠1→unresolved", "无 Key→诚实 unknown"], "combination": [], "entry": ["CLI subprocess", "HTTP /api/intent/decide"], "regression": ["test_phase4e_intent_entry", "test_phase4e_provider_wire"]},
    "truth_sources": ["docs.typesafe.ai 官方协议（2026-11-07 WebFetch）", "真实响应字节（待联调）"],
    "required_evidence": ["原始首错（真实响应形状）", "运行命令与退出码", "变更清单", "修复后结果", "未测项"],
    "network_budget": "真实外发；需用户授权 Key 环境变量名/预算/账号范围；当前 0 调用",
    "stop_when": "用户决策齐备后联调；任一字段映射未证实前不宣称 Jev 已接入"
  },
  {
    "record_state": "blocked_awaiting_user_decision",
    "task_id": "Phase4E/T7-real-deepseek",
    "parent_prompt": "WORKBUDDY_EXECUTION_UPGRADE_V2_2026-11-07.md",
    "parent_prompt_sha256": null,
    "git": {"base_commit": "c7f8f0d", "branch": "work/phase4e-protocol-readiness", "dirty_before": "clean"},
    "goal": "DeepSeek 日常解释生成候选的真实联调（finish_reason/截断/缺 model 分支）",
    "allowed_paths": ["src/finrisk/providers.py", "src/finrisk/modeladapter.py"],
    "protected_semantics": ["F08 失败不冒充成功", "非 stop 结束一律 invalid_format"],
    "authorized_contract_delta": "Phase 4E/T4 已授权 DeepSeek 分支补全",
    "inputs": ["FINRISK_ROLE_DEEPSEEK_CREDENTIAL_ENV（仅变量名）", "真实生成响应"],
    "outputs": ["结构化解释候选", "传输/JSON/契约三态分离"],
    "entry_chain": "CLI model-probe --role deepseek --live→服务端 LIVE_EVALUATION→DeepSeekJsonProvider",
    "preserved_fields": ["解释仅供人工复核", "预算账本绑定"],
    "checks": {"positive": ["正常生成候选"], "negative": ["非 stop/空白/截断/缺 model→invalid_format"], "combination": [], "entry": ["CLI subprocess"], "regression": ["test_phase4e_provider_wire"]},
    "truth_sources": ["TokenHub 实际渠道响应（待联调）"],
    "required_evidence": ["首错", "命令/退出码", "变更清单"],
    "network_budget": "真实外发；需确认 DeepSeek 账号已开通及预算上限",
    "stop_when": "账号/预算授权后联调；不擅自扩大消费"
  },
  {
    "record_state": "blocked_awaiting_user_decision",
    "task_id": "Phase4E/T7-real-hy4",
    "parent_prompt": "WORKBUDDY_EXECUTION_UPGRADE_V2_2026-11-07.md",
    "parent_prompt_sha256": null,
    "git": {"base_commit": "c7f8f0d", "branch": "work/phase4e-protocol-readiness", "dirty_before": "clean"},
    "goal": "HY4 显式有界评测联调（json_schema 兼容性、目录价 6/18 预占）",
    "allowed_paths": ["src/finrisk/providers.py", "src/finrisk/modeladapter.py", "src/finrisk/routing.py"],
    "protected_semantics": ["HY4 默认禁用+受控开关", "unknown_price_without_reserve 闸门", "费用授权分离"],
    "authorized_contract_delta": "Phase 4E/T3 已授权 HY4 价目 6/18 与受控评测路径",
    "inputs": ["FINRISK_ROLE_HY4_CREDENTIAL_ENV（仅变量名）", "HY4 json_schema（待联调）"],
    "outputs": ["受控对照候选", "保守预占估算"],
    "entry_chain": "CLI model-probe --role hy4 --live（独立显式开关）→服务端 LIVE_EVALUATION→预算 v3",
    "preserved_fields": ["HY4 不进入日常在线调用", "用途限制"],
    "checks": {"positive": ["受控对照生成"], "negative": ["无 Key/无预算→缺失项报告不偷偷试调用"], "combination": [], "entry": ["CLI subprocess"], "regression": ["test_phase4e_budget_recovery"]},
    "truth_sources": ["cloud.tencent.com HY4 价目页（2026-11-07）", "真实 schema 响应（待联调）"],
    "required_evidence": ["首错", "命令/退出码", "变更清单"],
    "network_budget": "真实外发；需确认 HY4 单独开通范围与对照预算",
    "stop_when": "明确预算/账号授权后；保持 HY4 有界"
  },
  {
    "record_state": "not_run_no_browser",
    "task_id": "Phase4E/T7-ui",
    "parent_prompt": "WORKBUDDY_EXECUTION_UPGRADE_V2_2026-11-07.md",
    "parent_prompt_sha256": null,
    "git": {"base_commit": "c7f8f0d", "branch": "work/phase4e-protocol-readiness", "dirty_before": "clean"},
    "goal": "浏览器页面真实交互验证（工作台对话/任务/复核/导出入口）",
    "allowed_paths": ["src/finrisk/web/server.py", "src/finrisk/cli.py"],
    "protected_semantics": ["F24 CLI 与工作台共用一套业务规则", "HTTP 200 ≠ 浏览器已验证"],
    "authorized_contract_delta": "无；仅验证，不改代码",
    "inputs": ["真实 Chrome/CDP 或等价"],
    "outputs": ["页面可达性/交互证据"],
    "entry_chain": "浏览器→HTTP 服务端→actions/api",
    "preserved_fields": ["页面不做业务计算"],
    "checks": {"positive": [], "negative": [], "combination": [], "entry": ["HTTP 真实客户端（已覆盖）"], "regression": ["test_web_workbench"]},
    "truth_sources": ["Phase 4E 报告 §9 ③：浏览器页面交互未测"],
    "required_evidence": ["浏览器截图/脚本日志", "交互路径"],
    "network_budget": "本地 HTTP，0 厂商调用",
    "stop_when": "无浏览器条件则标 NOT_RUN，不代浏览器验证"
  },
  {
    "record_state": "unverified_advisory_only",
    "task_id": "Phase4E/T7-semantic",
    "parent_prompt": "WORKBUDDY_EXECUTION_UPGRADE_V2_2026-11-07.md",
    "parent_prompt_sha256": null,
    "git": {"base_commit": "c7f8f0d", "branch": "work/phase4e-protocol-readiness", "dirty_before": "clean"},
    "goal": "解释草稿与意图候选的语义质量人工审阅",
    "allowed_paths": [],
    "protected_semantics": ["F08 失败不冒充成功", "模型产出为 advisory"],
    "authorized_contract_delta": "无",
    "inputs": ["advisory 输出样本"],
    "outputs": ["语义质量评估"],
    "entry_chain": "模型产出→人工审阅",
    "preserved_fields": ["仅供人工复核"],
    "checks": {"positive": [], "negative": [], "combination": [], "entry": [], "regression": []},
    "truth_sources": ["Phase 4E 报告 §9 ⑤：语义质量未评估"],
    "required_evidence": ["人工审阅记录"],
    "network_budget": "0",
    "stop_when": "本轮只验结构；语义质量待人工审阅，不宣称已评"
  },
  {
    "record_state": "deferred_out_of_4e-scope",
    "task_id": "Phase4E/T7-export",
    "parent_prompt": "WORKBUDDY_EXECUTION_UPGRADE_V2_2026-11-07.md",
    "parent_prompt_sha256": null,
    "git": {"base_commit": "c7f8f0d", "branch": "work/phase4e-protocol-readiness", "dirty_before": "clean"},
    "goal": "草稿接入正式导出链路（F7 人工复核后导出）",
    "allowed_paths": ["src/finrisk/actions.py", "src/finrisk/report.py"],
    "protected_semantics": ["F10 发布门禁不可绕过", "F09 复核绑定版本"],
    "authorized_contract_delta": "Phase 4E 明确本轮不接正式模型报告导出",
    "inputs": [],
    "outputs": [],
    "entry_chain": "（未接）",
    "preserved_fields": ["导出门禁"],
    "checks": {"positive": [], "negative": [], "combination": [], "entry": [], "regression": []},
    "truth_sources": ["Phase 4E 任务书 §9 / 报告 §8"],
    "required_evidence": ["后续阶段实现"],
    "network_budget": "0",
    "stop_when": "非 4E 范围；登记待办，不伪称已接"
  }
]
```

## 3. 规约变化 / 核心语义差异（B）

- **本轮无核心语义变化**。规范性基线（F01–F10、发布门禁 F10、费用授权、人工复核 F09）未改。
- Phase 4E 既有授权变更（T1 Jev 协议、T2 意图真实入口、T3 预算 v3）已按 Phase 4E 任务书授权落盘于 prior 提交（`docs/Phase4E.md` 为证据），本轮**不重复索要确认**。
- 若未来出现真正新核心语义变化，按 V2-B 提交变更请求（`change_id / 原条款与版本 / 矛盾证据 / 用户授权 / 建议差异 / 保持不变项 / 兼容迁移 / 正反例 / 回退影响`），超出授权才请求决策。

## 4. 完整变更范围与关键调用链（4E 已落盘，本轮仅归档）

- **协议映射（Jev）**：`ModelRequest.jev_questions: Mapping[str, Mapping]` → `providers.JevStateProvider` 按 map 编码 → `_parse_answers` 按 question_id+声明类型关联 → `_parse_choice`（choice∈criteria、概率和=1、PROB_SUM_TOLERANCE=0.005、`selected_probability` 另存、confidence 仅记录）/ `_parse_noul`（0–1 有限数，字符串/bool/NaN/越界→unresolved）/ `_parse_score`。下游 `JevIntentDecider.decide` 消费归一化结果。
- **意图真实入口**：`actions.decide_intent` → `ctx.minimize()` 白名单快照（原话/脱敏映射不出服务端，`fingerprint()` sha256 跨进程稳定）→ `load_role_config(role, env)` 读 `FINRISK_ROLE_{ROLE}_*` 17 键（默认 off，Key 存在不自动启用）→ 受限 `ModelRuntime`（绑定工作区持久账本）→ `JevIntentDecider` → `record_decision`（仅审计、`executable=False`）。CLI `intent-decide`/`model-check`/`model-probe`；HTTP `/api/intent/decide`、`/api/explain/cancel`。
- **预算预留与结算（v3, sqlite3 单事务）**：`BudgetLedger._read_write` `BEGIN IMMEDIATE` 读最新→mutate→原子提交；`reserve`(uuid)/`settle`(`settled` 幂等回执)；`calls_by_role`/`by_role`/`_role_reserved` 角色独立；`unknown_price_without_reserve` 闸门；v1/v2 迁移改名保留不猜币种；并发首次初始化 0.3s 重读区分「初始化中」与「持久截断」。
- **事务提交**：沿用 `Transaction.md` 七步；意图决策层不进 `store.tx()`（§9.4）；审计独立连接/事务。
- **依赖失效**：意图/解释不改变业务事实、计算、复核、发布资格（F05/F09/F10）。
- **人工复核与发布资格**：F09 绑定 `(claim_version, review_basis_hash)`；F10 `export_gate` 无 bypass。4E 未触碰导出链路（见 §2 T7-export）。

## 5. 独立真值与正反例（D）

- **协议真值来源**：官方 `docs.typesafe.ai`（quickstart/choice/noul/score/confidence/companion-noul，2026-11-07 WebFetch 第一手）与 TokenHub 价目页。测试夹具为**独立 wire 样例**（URL+核查日期），**非适配器自生成**。
- **反例探针**：`tools/phase4e_gap_probe.py` 用 `LEGACY-REPLICA`（逐行复刻 4D 交付代码；4D 源码已被 4E 覆盖，无法直接取回）before **5/5** → 当前真实代码判据 after **0/5**（`var/phase4e/gap-probe-before.json` / `gap-probe-after.json`）。
- **防止「替身与实现共享未核实前提」**：T5-A 要求把当前「questions 是 list」断言从正例改为**应拒绝/legacy 反例**；旧自造 list 形状作为 negative 保留，不与被测函数拼同样的 expected。
- **财务/API/人工标签分源**：披露事实来自 PDF（tier 由 `tests/` 夹具或真实抽取）；API 契约来自官方页面；语义质量需人工审阅（§2 T7-semantic，UNVERIFIED）。

## 6. 实际运行命令、退出码、源码版本、证据（E）

- **命令**：`cd D:/Financial Agent/dev/finrisk && .venv/Scripts/python.exe -m pytest --basetemp var/pytest-tmp-4e-v2-20261107T175733 --junitxml var/review/run-20261107T175733/junit.xml -q`
- **run_id**：`20261107T175733`；日志 `var/review/run-20261107T175733/pytest-full.txt`；junit `var/review/run-20261107T175733/junit.xml`（均位于 gitignored `var/`，不入库，仅引用）。
- **源码版本**（CLI `probe`）：`source_hash=d90aac308df1f1452e57aef6a8c371decbcbb445c0632064dc5efeba869cb79b`，`docs_hash=9bf83fee02a8736210f80d9923b189a9ac8bf7ca964dd272c71097aac36485bd`，`config_hash=9659e3962836f66e19fd593320a1fe53403b2cd9dd8a9b76ab85baf0b641e098`，`build_hash=source_hash`，`model_mode=none`，`model_runtime_mode=off`，`real_call_verified=false`，`code_version=0.4.1-phase3b1`，Python 3.13.14，pytest 9.2.0，hypothesis 6.170.14。
- **退出码**：本轮全量后台运行 **0**（6m58s）。CURRENT_RUN 结果：**678 collected / 0 errors / 0 failures / 0 skipped**（junit `var/review/run-20261107T175733/junit.xml`）。与 prior 全量一致，确认当前 HEAD `c7f8f0d` 经当前证据验证。
- **历史 prior 全量**（同 source_hash）：678 collected / 0 err / 0 fail / 364.77s。

## 7. 原始失败、修复原因与重跑结果（来自 4E 首跑，已另存不覆盖）

- **4E-B 首跑**：`actions.decide_intent` 引用未导入的 `explain` → `NameError`（真实调用路径运行期崩溃）。修复：补 `from . import explain`。
- **4E-B 测试侧**：`_CaptureOpener` 固定 `choice="explain"` 与「2026」脱敏误判（Redactor 按设计保留年份）→ 改动态响应构造、断言改脱敏原话数字。
- **4E-C 首跑**：worker argv 索引错（`json.loads(sys.argv[3])` 应为 `sys.argv[2]`）→ 修复后 7/7。
- **全量首跑 677/1**：双子进程竞争最后额度间歇失败 → 根因「并发首次初始化空白账本误判」（sqlite 连接先建 0 字节文件，B 读到空白被 fail-closed 误拦）→ `modeladapter.load()` 加 0.3s 重读窗口；15 轮竞争 0 失败。
- **证据**：`var/phase4e/pytest-*-first-run.txt`、`pytest-full-suite-4e-final.txt`、`junit-final.xml`（均标 `LEGACY-REPLICA` / CURRENT_RUN，不混为原 4D 源码实测）。

## 8. Git 实际状态（G7，本轮）

- 复用既有仓库：`work/phase4e-protocol-readiness` @ `c7f8f0d`，**clean**（0 修改、0 未跟踪，`git status --short` 空、`git ls-files --others --exclude-standard` 计数 0）。
- 本轮交付 3 文件经**一个小提交**（如 `docs(audit): add v2 execution-upgrade review package (run-20261107T175733)`）入分支；**无远端、不 push、不公开**。
- 敏感扫描：本目录无密钥/`.env`；`var/` 运行产物（含 junit 日志、pytest tmp）被 `.gitignore` 排除，不入库；`build_manifest.json` 与 3 份公开 PDF 白名单已纳管。

## 9. 未验证项与下一步阻塞（七）

1. **真实 provider 鉴权/生成/费用**：完全未测（无 Key、无预算授权、账号范围未确认）；全部 fail-closed 路径已测（缺凭据→诚实 unknown）。**停止点**：用户需提供 ① API Key 环境变量名（不贴密钥）② 消费预算/调用上限与授权 ③ 账号开通范围（HY4≠DeepSeek/Jev）④ 首次真实调用后由用户确认注册 `PROVIDER_MAPPINGS`、`provider_contract_verified=True`。齐备前不发起真实调用。
2. **浏览器页面交互**：NOT_RUN（无浏览器条件），不代浏览器验证。
3. **语义质量人工审阅**：UNVERIFIED（advisory 结构已验，语义质量待人工）。
4. **草稿→正式导出链路**：4E 明确不接，登记待办。
5. **平台/MCP/在线取数/极智**：保持「未接入」登记，不以本地候选/架构图冒称已接。
6. **D1–D5 v2 评审合并、V1 彩排录制、A8 打包**：后续阶段，非阻塞本轮。

## A. v2 规约自身正反例（G，用真实现有记录说明）

1. **小修不被顶层卡**：本轮仅新增流程证据包（文档），未改产品语义；4E 的 T1/T2/T3 修复已在 prior 提交按任务书授权完成，未重复索要顶层确认。
2. **未授权降门禁能被暴露**：预算 `unknown_price_without_reserve` 闸门与 `HY4 默认禁用` 在 4E 测试中显式覆盖；`provider_contract_verified` 与「账号开通/近期健康」分开记录，不能要求用户对协议正确性作技术背书。
3. **风险清单为空仍深审**：Jev 适配器（`providers.py`）与预算（`modeladapter.py`）为关键链路，4E 要求**全量重跑**而非仅看执行者挑选的风险片段；本轮重跑即为此。
4. **新增文件不在普通 diff 仍被发现**：`git diff` 不含未跟踪文件；用 `git ls-files --others --exclude-standard`（本轮计数 0，clean）与 `git add -n <path>` 可发现。后续提交前将复核该清单。
5. **替身与实现同错协议能被独立 wire 暴露**：4E 把「questions=list」从正例改为应拒绝反例；`LEGACY-REPLICA` 探针 before 5/5→after 0/5 证明修复，而非用自造列表互证。
6. **旧源码仅复刻不升为原版本实测**：`docs/Phase4E.md` 明标 `LEGACY-REPLICA`（4D 源码已被覆盖，无原版可取）；GAP 探针是复刻诊断，不冒充 `ORIGINAL_VERSION_RUN`。

## B. 版本约束（F）

- **版本身份分离**：`source_hash`（build.py 对 src+tools+tests 内容哈希）、Git commit（`c7f8f0d`）、测试 run（run_id `20261107T175733`）三者不同；dirty 代码不冒称该 HEAD 已测；不把 commit SHA 写进同次提交（`.git-local/` 存运行身份）。
- **当前关键源文件 sha256（HEAD c7f8f0d，前 16 位）**：
  - `src/finrisk/providers.py` `b6d5051df73d4d33`
  - `src/finrisk/modeladapter.py` `bae4debfa1605a1e`
  - `src/finrisk/intent.py` `9dbbe0ddcef881f1`
  - `src/finrisk/routing.py` `45dbfcff1c3015d1`
  - `src/finrisk/actions.py` `16d83e782fab1a48`
  - `src/finrisk/cli.py` `12130abd005b0d79`
  - `src/finrisk/web/server.py` `f497979ad74c5183`
  - `src/finrisk/explain.py` `5eaeed6495b34fb6`
  - `tests/unit/test_phase4e_provider_wire.py` `d6fc9ab4d217cf31`
  - `tests/integration/test_phase4e_intent_entry.py` `268cd3a08cb22a17`
  - `tests/integration/test_phase4e_budget_recovery.py` `4e089e7f742792db`
- **source_kind 标注**：prior 全量 678 = `CURRENT_RUN`（当时）；4D 644 = `HISTORICAL_LOG`（Codex 只读核对日志+hash）；GAP 探针 = `LEGACY-REPLICA`；静态发现 = `STATIC_FINDING`；本轮重跑 = `CURRENT_RUN`（进行中）。旧源码不存在时如实说明，不补造历史提交。
- **contract_drift**：当前 HEAD 与 `build_manifest.json` 一致（probe 即 manifest 值），无未授权差异；若未来出现差异，按 V2-F 列明与授权 delta 的对应并验证兼容性，未授权差异阻止相关集成，不自动改 expected。

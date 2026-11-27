# Phase 4H：查看范围、复用身份、纠正链取消——独立审查三项发现的责任层修复

状态：2026-11-08 工程交付报告。承接 Phase 4G 候选；**不改写初赛 2026-11-06 13:29 提交基线**，
业务范围仅 `dev/finrisk/`。本文只陈述本轮实际执行、实际文件与可核验结果。

## 1. 本轮事实与基线

| 项 | 值 |
|---|---|
| 审查起点 HEAD / 分支 | `2e8ff7433bcdb9271474100e4f51ff4a0618ddc7` / `work/phase4e-protocol-readiness` |
| 审查起点候选 `source_hash` | `f4fed92c692a4773e124d026fa40f3dc8f8ca3c41875cf40d5ac266a0b5e2be8` |
| 本轮冻结后 `source_hash` | `be5cf7b1fe16f7cdee9d13ae3587c3510ae04d79de26ab71076d153381c130c0` |
| 历史 818 全量 | 属上一候选，**保留原版本含义**，不与本轮数量相加 |
| 本轮最终全量 | **847 / 0 失败 / 0 错误 / 0 跳过 / 334.103s / exit 0** |

证据目录 `.git-local/phase4h-20261108T075632/`（本地，未打包为提交材料）。
冻结短契约：[Phase4H-Contract.md](Phase4H-Contract.md)。

### 三项独立首错（离线 wire 替身复现，非真实模型结论）

复现器 `audit_wb_handoff.py` 只使用临时夹具库与明确标注的离线 wire 替身；
原始证据 `reproduce-before.txt` 与 `independent-wb-review-20261107T233906/review.json`。

| # | 修前实际结果 | 修后实际结果 |
|---|---|---|
| T1 | 「只显示归母净利润这一项」返回 `read`，但 `returned_fact_count=14` | 只返回目标 1 条；`resolved_scope.kind=refs`、`requested_refs` 恰为目标 ID；跨任务/未知/过期序号/修订变化一律 `unresolved` 并给具体澄清 |
| T2 | 运行时改 `SYSTEM_PROMPT` 文本但不改版本标签 → `reused=true`、同一 `draft_id`、生成尝试仍 1 | 改 SYSTEM 文本 / schema / 校验规则 / thinking 均不复用；完全不变的请求仍复用且外发 0；旧身份缺字段的历史草稿保留但不作当前缓存 |
| T3 | `prepare_correction` 后取消原 `request_id`，纠正结果返回仍 `generated` | 同路径返回 `cancelled`、`items=[]`，首错草稿/取消事件/纠正回执全部保留；另一根请求不受影响 |

## 2. 根因

- **T1**：`assistance.prepare_response` 的 `read` 分支直接调用 `api.fact_rows(ws, task)` 返回整任务；
  `JevIntentDecider` 的主 Choice 只给 `kind`，`IntentCandidate.refs` 默认空，服务端拿不到目标身份。
- **T2**：`call_identity` 只含提示词/schema **版本字符串**与 provider/model/协议/thinking；
  `_find_reusable` 按这些与输入/依据判等，未绑定实际消息资产或数值/引用校验策略。
- **T3**：`prepare_correction` 创建 `REQ-CORRECTION-*` 新 ID；`complete_generate` 只检查本次
  `prepared.request_id`。父请求在纠正已准备/等待期间取消，子尝试看不到父标记。
- 附带真实产品缺陷（首跑测试抓到）：`request_id = sha(input_hash + 秒级时间)` 同秒碰撞，
  会让「改了提示词后的新尝试」覆盖首版草稿文件，并让两个逻辑根请求撞 ID。改为 `uuid.uuid4().hex`。

## 3. 责任层修复

### T1 目标选择 `target-scope-v1`（新 `src/finrisk/scope.py`）

- 复用 `Referable.ref_id/ordinal/revision_no`、`IntentCandidate.refs`、`ProposedStep.refs`，不新增核心域对象。
- `registry_fingerprint(task_id, task_version, refs)` 绑定序号只在该清单/版本下有效；
  同**一次** Jev 请求内新增受限问题 `q_target_scope::<fp>`（Choice: all/refs/unknown）与
  `q_target_pick/drop::<fp>::<ordinal>`（Noul 0–1），`TargetAnswer` 为结构化答案，不用正则/关键词定开放语义。
- `resolve_scope()` 由代码最终裁定：未知、跨任务、错类型、修订变化、指纹过期、picks/drops 冲突
  一律 `unresolved`，**缺目标不默认 all**。金额/全文 PDF/测试答案不送 Jev。
- `api.fact_rows(..., fact_ids=...)` 服务端按对象 ID 过滤；`build_explanation_input(..., scope=...)`
  同步过滤 facts / evidence / calculations **及校验上下文白名单**；按明确计算依赖补入的对象登记
  `dependency_refs`，与 `requested_refs` / `excluded_refs` 分列，不扩成整份报告。
- 接线：`actions.referable_registry` / `decide_intent` 返回 `scope_registry_hash` / `target_scope`；
  `assistance` 的 auto 与显式入口共用同一代码校验；CLI 新增 `--scope all|refs:<id>[,...]`，
  HTTP `scope` 字段，前端显示 `kind` / 请求项数 / 清单版本 / 依赖项数 / 逻辑请求 ID。

### T2 缓存复用身份

- `explainprompt.py` 新增 `prompt_contract_hash()`（SYSTEM + USER 模板 + 实际 OUTPUT_SCHEMA +
  FORBIDDEN_TOP_LEVEL_KEYS）、`validation_policy_version()`（显式版本 + 运行时校验资产指纹）、
  `correction_policy_version()`（策略 ID + 实际反馈文本指纹），全部取自运行时真实资产、不含 Key、不可由前端填写。
- `_find_reusable` 要求旧草稿覆盖当前**全部**身份键且逐项相等；缺字段的历史草稿保留、不删除、不回填。
- 三类身份分离：`logical_generation_id`（工作区+input_hash+basis_hash+scope）、
  `attempt_identity`（实际 messages/schema/config 摘要）、`call_identity`（可复用结果身份）；
  草稿另存 `request_summary`，纠正前后回执可关联同一逻辑请求。

### T3 取消覆盖同模型纠正链

- 草稿与 `PreparedGeneration` 增量 `logical_request_id` / `root_request_id` /
  `parent_request_id` / `attempt_id`；旧记录按自身 `request_id` 兼容，不按文件 mtime 猜根身份。
- **三个检查点**：创建尝试前、派发前（`invoke_prepared`，路径快照、网络等待不持全局锁）、
  返回接受前（`complete_generate`），检查自身 + 根 + 父整条链。
- 迟到结果隔离为 `cancelled`、无可用 items；不回滚事实、不伪称费用已退；新 `request_id`
  不自动构成新授权；纠正不得切换 provider/model。

## 4. 真实验证暴露的 T1 补充修复（第二轮）

首跑真实小批（08:26）记录于 `real-scope-first-run-diagnosis.txt`：真实 DeepSeek 外发 3 次，
生成草稿全部失败；HTTP 403（脚本缺 `X-Finrisk-Token`）；Jev 被 per-task 上限 3 拦住。
用副本库复算 `build_explanation_input` 后定位到三处 T1 范围内的真实缺口并修复：

1. `build_explanation_input` 内部 `scope=replace(...)` 是局部变量，**未回传调用方**：
   响应/草稿的 `dependency_refs` 为空、`excluded_refs` 却仍列着被依赖补入的对象，与实际生成输入矛盾。
   → 回传权威 scope；`prepare_generate` 与 `prepare_response` 用它更新草稿、响应与派发参数。
2. `excluded_refs` 未剔除依赖补入对象 → 请求/依赖/排除三者现在互斥且同源。
3. CLI 未传 utterance 时 `focus_t` 回退到 `task.focus=['revenue']`，而本次范围只有归母净利润；
   真实输出首句即「关注指标为营业收入（revenue），但本次范围内没有可用的营业收入事实」。
   → 局部 refs 且调用方未显式给 focus 时，焦点收窄到范围内事实的 `field_code`；
   `payload.task.focus` 保留任务原始焦点以便追溯。

配套新增成对断言 `test_t1_explicit_local_explain_scope_and_focus_are_authoritative`，
比较响应 / 草稿 / 模型输入三处范围、依赖与排除无交集、可见材料 ⊆ 请求∪依赖、焦点 ⊆ 范围内字段。

中文期间叙述（「2026 年 1—9 月」）触发无来源数字门禁：属数字扫描器口径边界。
按任务书 F.3/F.4 **未放宽任何结构/数值校验规则来换取 generated**，如实列为剩余差距。

## 5. 正反例、首跑红记录与回归

失败先定位层次，原始记录另起文件保存，未删除 / skip / 弱化断言。

| 阶段 | 结果 | 定位 | 证据 |
|---|---|---|---|
| 成对用例首跑 | 28 例 / 4 失败 | 1 例测试构造（CLI subprocess 漏传 `--db`）；3 例产品责任层（同秒 `request_id` 碰撞覆盖首版草稿、两个逻辑根撞 ID） | `phase4h-first-run-failures.txt` |
| 相邻集合首跑 | 384 例 / 1 失败 | F2 文案校准删去「思考模式」，既有断言用它证明 fail-closed 原因确为思考模式门禁；**保留断言**，在产品异常消息中恢复该词并维持 F2 口径 | `adjacent-first-run-failures.txt` |
| 修后成对 | **29 / 0 / 0 / 0 / exit 0** | — | `junit-phase4h-paired-final.xml` |
| 修后相邻集合 | **384 / 0 / 0 / 0 / exit 0** | — | `junit-phase4h-adjacent-after.xml` |
| 最终全量 | **847 / 0 / 0 / 0 / 334.103s / exit 0** | 解释器 3.13.14、pytest 9.2.0、全新 `--basetemp`、运行前后 hash 一致 | `junit-phase4H-full-final.xml`、`full-final-evidence.txt` |

T1 正例：全部事实 / 单指标 / 第二项 / 两个目标 / 局部解释请求-依赖分列；
反例：单指标回全量、未知 ref、跨任务 ref、过期序号指纹、无指向「这一项不对」、
排除被当成选中、「不要改值只看某项」被当修改。
T2 正例：同资产复用外发 0；反例：改 SYSTEM 文本（版本标签不变）/ schema / 校验规则 /
thinking / legacy 身份缺字段，并证明 wire 请求正文真的消费对应资产。
T3 六个时点 + 独立审查路径 + 另一根请求不受影响 + HTTP 并发期间取消/读取可达。

## 6. 真实入口与三模型本轮角色

同一真实公开季报：交通银行 601328 / 2026 Q3 / 24 页、11 事实、6 计算；从
`var/task-assignment-live.db` 复制到临时工作区，**原库未写**。`offline_wire_double_used=false`，
凭据只由产品后端按需读三个固定 Windows 目标，未读取/展示 Key 值、前缀、长度或哈希。

| 角色 | 本轮职责 | 真实 / 替身 / 复用 |
|---|---|---|
| Jev | 受限意图、深度、目标范围判断（模型理解语义） | 真实外发 1 次，返回 `upstream_error HTTP 451`，未取得可用判断；离线 wire 替身用于成对用例 |
| DeepSeek | 局部范围的日常解释草稿 | 真实外发 5 次（首轮 3 + 第二轮 2：首次不合规 + 同模型纠正一次）；第二轮生成合格草稿 1 条；复用 1 次外发 0 |
| HY4 | 局部范围的深入分析草稿 | 真实外发 2 次（首次不合规 + 同模型纠正一次），生成合格草稿 1 条 |
| 代码 | 解析对象/守范围/守版本/守取消/确定性计算与校验 | 不调用模型即可完成的路径无外发 |
| 人 | 语义支持审阅与正式采纳 | **本轮 0 次**；`included_in_formal=0`、`review_count=0` |

第二轮真实入口结果（`real-scope-result-round2.json` + `real-scope-dispatch-audit.txt`）：

- **C1** 真实 CLI `assistant-run --mode daily --scope refs:<归母净利润>` → `generated`，
  structure/numeric `passed`，items=2，`test_double=false`；范围三处同源。
- **C1b** 完全相同的 CLI 调用 → 同一 `draft_id`、`reused=true`、**外发 0**。
- **C2** 真实 HTTP `POST /api/assistant/run`（带令牌，200）`mode=deep` + 两指标局部范围 →
  `selected_role=hy4`、`generated`、structure/numeric `passed`、items=4。
- **C3** 真实 Chrome/CDP 页面 auto 自然语言：Jev 端点返回 HTTP 451，页面按 fail-closed
  显示「当前判断不足以分派单一任务…」，未生成草稿。**脚本操纵浏览器不等于人工独立验收**。
- **C4** `GET /api/bootstrap` 200；等待期间读取可达由离线 HTTP 并发用例覆盖。

两轮真实网络外发合计 **8 次**（首轮 3 / 第二轮 5；DeepSeek 5 / HY4 2 / Jev 1），自动重试 0，
两次纠正均为同模型且各最多一次，未静默跨模型替换。费用 `observe` 未观测、
`cost_unobserved`，不提供金额或账单估计。`business_snapshot_unchanged=true`。
**结构/数值 passed 不等于语义支持、不等于人工采信、不等于可发布**；`semantic_support` 本轮不判定。

注意：验证脚本第二轮只重建了 `.db`、未重建同名 `.explanations/` 追加目录，
`real-scope-result-round2.json` 中的 `outbound_total=8` 混入首轮回执；已按回执时间戳
在 `real-scope-dispatch-audit.txt` 中重新分组核算，**原始回执未修改、未删除**。

## 7. 保留已有成果与表述校准（F2）

- 保留真实浏览器中 HY4/DeepSeek 两条显式路径成功、数值/ID 误拦修复与保护性门禁。
- `providers.py`、`tools/start_model_workbench.ps1`、`test_task_assignment.py` 中
  HY4 `enabled + json_schema` 的「必然失败 / 不支持同时启用」改为
  **「本项目当前配置下两次样本（6,000/6,000、16,000/16,000）实测失败 + 当前策略 disabled+8192」**，
  不写成厂商协议永远不支持；异常消息保留「思考模式」语义词以维持既有断言。
- 未改动 `real_call_verified=false` 的静态语义；真实回执各自绑定模型、时间与源码版本。
- 日期/ID 豁免只证明扫描器分类，不证明叙述期间或语义正确；保留无来源数字反例。
- 自动路由 `DEPTH_THRESHOLD=0.80` 未标定，未为跑绿降低；留出集旧样本不回填为通过。

## 8. 剩余差距（不得以本轮 847 全绿回填）

1. **Jev 自动自然语言真实联调未完成**：本轮真实端点返回 HTTP 451，未验证新增目标选择问题
   在真实线协议下的响应形状与映射；自动入口仍返回澄清（行为正确，但语义效果未验收）。
2. 中文期间叙述触发无来源数字门禁的扫描器口径边界；本轮未放宽校验。
3. 语义支持、人工复核、正式纳入：本轮全为 0 / `not_verified` / `pending`。
4. UI 在途取消交互：后台逻辑已修实，但页面拿不到在途根请求 ID 的可操作交互，未新增无效按钮。
5. 自动路由深度阈值标定、验证集/留出集分离标定未做。
6. 极智平台 Workflow、知识库、MCP、正式录片、复赛提交包、完整 N1 建单与多轮对话均未推进。
7. 真实费用未观测；本地运行证据是否可携带进提交包需单独登记。

## 9. 交付物

- 契约：`docs/Phase4H-Contract.md`；本报告：`docs/Phase4H-ReviewFix.md`。
- 责任层：`scope.py`、`intent.py`、`actions.py`、`api.py`、`explainprompt.py`、
  `explain.py`、`assistance.py`、`providers.py`、`web/server.py`、`web/static/app.js`、`cli.py`。
- 成对用例：`tests/integration/test_phase4h_review_fix.py`（29 例，永久标注离线 wire 替身）、
  `tests/integration/test_task_assignment.py`（Wire 结构化目标答案）。
- 证据：`.git-local/phase4h-20261108T075632/` 下的 junit、首跑失败记录、
  真实回执 `real-scope-*.json`、`real-scope-dispatch-audit.txt`、浏览器截图、
  `full-final-evidence.txt`（含 HEAD / dirty / hash 前后 / 命令 / 退出码）。

## 10. 后续增量：F-01 复用显示层修复（2026-11-08，用户「修 F1-01」）

本节是**新版本**的增量记录；上文 §1–§9 的 847 / `be5cf7b1…` 属 v0.12 历史快照，
不回填、不相加。本轮授权范围仅修独立复验发现的 F-01，不进入下一阶段。

### 10.1 首错定位（两处首次偏离）

1. `explain.draft_view` 先判 `status == DRAFT_GENERATED` 再判 `reused`，导致响应层
   `reused=True` 永远被首版状态遮蔽，页面详情只显示「真实模型生成的解释草稿」；
   离线定向补测实测 `reuse_display_reachable=false`。
2. `explain.prepare_generate` 的复用分支只给返回副本标 `reused=True`，从不
   `save_draft`，持久化草稿没有任何复用轨迹，历史列表无从回读。

### 10.2 责任层修复（保持两个事实不混淆）

- `draft_view` 改为**先判复用再判生成**，且只承认 `status=generated` 的复用，避免
  失败/取消草稿被误标成复用产物；复用且为测试替身时文案追加「测试替身，非正式」。
- 复用分支追加 `idempotent_reuse` 事件、`reuse_count`、`last_reused_at` 并
  `save_draft` 持久化；**持久化草稿的 `reused` 仍为 False**——首版草稿确实由模型
  生成过，若把它改成 True，GET 历史列表会把首次生成冒充成复用产物，也会混淆
  attempt=1 的语义。响应副本的 `reused=True` 表达「本次请求是复用」。
- `draft_view` 输出新增 `reuse_count` / `last_reused_at`；`web/static/app.js`
  草稿列表与详情显示「历史复用 N 次（最近…）」，让历史可追溯而不改写生成事实。
- 复用判定字段（`input_hash` / `basis_hash` / `workspace_id` / `call_identity` /
  `test_double`）与 `items` 均不变，幂等复用与「完全相同请求外发 0」不受影响。

改动文件仅 3 个：`src/finrisk/explain.py`、`src/finrisk/web/static/app.js`、
`tests/integration/test_phase4h_review_fix.py`。未触碰预算账本、路由或模型协议。

### 10.3 成对正反例与独立复验

新增 5 例（离线 wire 替身，永久标注）：入口响应显示/零外发、持久化轨迹与首版
事实、视图真实/替身/首次/失败四类组合、改提示词反例不追加复用轨迹、前端展示。
按用户 2026-11-08「WorkBuddy 结果独立复验门禁」，另写不引用本轮测试模块的隔离
脚本 `independent_f01_verify.py`（全新隔离库、自造夹具与替身、自己写断言），
**6/6 PASS**：实际入口第二次请求 `message`/`display_kind` 含「复用历史产物」、
派发计数恒 1，第三次仍复用，改 SYSTEM 后不复用且首版 `reuse_count=0`，
持久化 `reused=False`/`reuse_count=2`/2 条复用事件/items 未变，
历史列表视图不误标，`business_snapshot_unchanged=true`。

### 10.4 回归与版本链

| 集合 | 结果 | 证据 |
|---|---|---|
| 成对用例首跑 | 34 / 0 / 0 / 0 / 11.795s / exit 0 | `junit-f01-paired-first.xml` |
| 相邻集合首跑 | 390 / **1 failure** / 0 / 0 / 177.666s / exit 1 | `junit-f01-adjacent.xml`、`adjacent-first-run-failures.txt` |
| 相邻集合重跑（全新 basetemp） | 390 / 0 / 0 / 0 / 177.226s / exit 0 | `junit-f01-adjacent-after.xml` |
| **最终全量** | **852 / 0 失败 / 0 错误 / 0 跳过 / 346.813s / exit 0** | `junit-f01-full-final.xml`、`full-final-evidence.txt` |

相邻集合首跑的唯一失败是 `test_two_subprocesses_compete_for_last_call_slot`
（round 1，子进程 code=1，pytest 断言截断了完整 stderr）。独立诊断 30 轮双进程
竞争 0 失败；残留产物显示失败轮次 `*.migration-lock.sqlite3` 为 0 字节而通过轮次
为 4096 字节，静态线索指向 `BudgetLedger` 迁移锁并发初始化时序，但**完整 traceback
未留存、根因未确认**，按 R24 不把推断写成根因。该用例与断言未改、未弱化、未 skip，
与 F-01 改动文件无交集。原始失败保留，另登记为待授权的 **F-02（未修）**，
不当作通过、不并入「相邻集合通过」的分母叙述。

冻结后 `source_hash=b06898d4162d35908dc1497c39f3cb583651d4f894462ee3caf6f86b60172a95`，
全量运行前后一致；解释器 3.13.14 / pytest 9.2.0，HEAD 仍为 `714c873…`，
dirty 含用户自有的两份根目录规则修改（保留不动）。

### 10.5 本轮边界

**真实模型外发 0 次、费用 0**；所有 F-01 断言与独立复验均为离线 wire 替身，
只证明责任层与视图行为，不冒充真实模型质量、语义支持或人工验收。§8 的全部
剩余差距仍成立；F-02 为新登记的未修项。停在「F-01 修复、回归、文档与本地 Git
交付完成」，不自行进入下一阶段。

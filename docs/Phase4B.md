# Phase 4B：N5 解释链路五处「服务端责任层」缺陷修复（仍停在真实调用阻塞点）

记录日期：2026-11-07。阶段：Phase 4B。**本轮是离线责任层修复，不是模型接入、不是语义表现验证，也不是复赛验收通过。**

## 0. 本轮依据、范围与停止点

- 初赛基线 `SUBMISSION_BASELINE.md`（2026-11-06 13:29 提交稿）§9 的 11 项固定块由本轮任务书正文显式给出；本文按实际证据填写阶段/状态/差距。
- 本轮阶段（固定块第 9 项）：用户复核 Phase 4A 代码后提出 5 个责任层缺陷，要求**先用反例复现、再修责任层、不能仅增加几个关键词**；范围仅限 `D:/Financial Agent/dev/finrisk/` 的业务修改 + 材料必要同步；停止检查点是修复与回归完成后停止。
- 当前实现/待验证/方案差距（固定块第 10 项）：F5/N5/G4（T4）的适配器、提示词、输出契约、草稿状态机与 CLI/HTTP/页面入口在 Phase 4A 已落盘；本轮补齐的是**服务端资格筛选、复用身份与工作区隔离、预算执行约束、完整契约校验、复合依据重核**。HY4/TokenHub 官方协议、本机凭据来源、额度/预算边界、真实调用授权**仍不具备**；`PROVIDER_MAPPINGS` 保持空，真实 provider 调用数 **0**、费用 **0**、`real_call_verified=false`。
- 旧错防复发（固定块第 11 项）：R01 模型决断/代码守界、R11 来源定位与语义支持分开、R12 已完成措辞对应实际动作、R16 测试真值独立、R17 正反例与故障注入、R18 首跑与重试、R21 费用不编造、R24 首错定位责任层。
- 边界：WorkBuddy / ChatGPT / Codex 只是开发工具，产品运行时模型调用必须由 `src/finrisk/` 后端发出；未新增模型、未新增第二套检索算法、未重写内核、未接平台/MCP、未录片、未打包、未改动外部共享知识库与演示数据。
- **停止点**：完成五处缺陷修复与离线回归后停止；不自动进入真实模型调用、Jev、多 Agent、其他任务类型、平台迁移或正式录片。

## 1. 五处缺陷与「先反例复现」

用户复核的核心意见：**修复要发生在服务端构造输入 / 执行约束的地方，不能只让模型「注意区分状态」；替身永久标注只是必要条件，缓存身份与工作区隔离必须一起成立；配置里写了上限不等于实际入口守住了上限；草稿复核不能等接入 `report.py` 后才补当前依据重核；下一轮必须先用反例复现。**

据此先写 `tools/phase4b_gap_probe.py`（只用临时目录，不改演示数据、不联网），修复前 `gap-probe-before.json/txt` **5/5 `reproduced: true`**：

| 编号 | 缺陷（反例可复现的现象） | 责任层 |
|---|---|---|
| D1 | 未确认事实、`blocked/invalidated/historical` 计算结果仍进入 `facts/calculations` 与允许数值；提示词却写「已由代码确认」，把筛选责任推给模型 | 服务端**输入构造** `build_explanation_input()` |
| D2 | `StubProvider` 结果虽标 `test_double`，但 `real` 模式仍可复用同一草稿；同目录两个 DB 共用草稿目录；复用只比 `input_hash+basis_hash` | **复用身份 + 工作区隔离** `_find_reusable()` / `_root()` |
| D3 | `max_calls_per_task` / `max_calls_total` / `cost_budget` 只写在配置里，`self.calls` 每次从 0 起算，重新运行 CLI 或新 Runtime 就清零 | **执行入口** `ModelRuntime.invoke()` |
| D4 | `OUTPUT_SCHEMA` 未真正执行（额外字段/类型/嵌套/枚举/const 都能通过）；主体/期间/单位可从全局集合碎片拼接；六位数字无条件当证券代码；中文紧贴数字整段漏扫 | **输出契约与数字扫描** `validate_output()` / `classify_numbers()` |
| D5 | 草稿生成后依据变化，`record_review()` 仍按旧 `basis_hash` 接受复核 | **复核提交入口** `record_review()` |

## 2. 逐项修复（改在责任层，不改几个关键词）

| 编号 | 文件与位置 | 落地约束 |
|---|---|---|
| D1 | `src/finrisk/explain.py`：`_fact_eligible()` / `_calc_eligible()` / `build_explanation_input()`；`src/finrisk/explainprompt.py`：`SYSTEM_PROMPT` | facts 只含 `ACTIVE`、有 `normalized_value`、非推导值、`CONFIRMED_*`、有一手证据且属于当前任务、无歧义标记、通过 `gates.can_use_in_calc()`；calculations 只含 `APPLIED`、非 `invalidated`、非 `historical`、有结果且 `arithmetic_check` 无 finding。被排除项进 `excluded_materials` 并附原因；候选值不进 `allowed_values/allowed_tokens`。提示词改为「服务端已按可用资格筛选」「筛选发生在服务端」，并明确 `excluded_materials` 不是依据、candidates 数值不是来源 |
| D2 | `explain.py`：`workspace_id()` / `_root()` / `call_identity()` / `_find_reusable()` / `_adapter_readiness()`；`modeladapter.py`：`StubProvider.is_test_double=True` | 草稿根按 `<db 文件名>.explanations/` 隔离，`workspace_id` 由解析后的 DB 绝对路径哈希生成，`load_draft/list_drafts` 过滤工作区；`call_identity()` 比较 `model_mode/provider/model_id/endpoint/prompt_version/schema_version/request_mapping_version/response_mapping_version/adapter_type/adapter_label/test_double`；复用只在适配器 readiness 通过之后考虑，`DisabledProvider`/`UnconfiguredProvider` 不进入复用；`StubProvider` 结果永久 `test_double=True` |
| D3 | `modeladapter.py`：`BudgetLedger`、`ModelRuntime.invoke()`、`ModelRequest.task_id`；`explain.py::generate_draft()` | 持久账本按工作区落盘，`check()` 在**执行点**判 `max_calls_total/max_calls_per_task/cost_budget`，`commit()` 累计；只计真实发出且 `test_double=False` 的调用；费用只取 provider 实际返回的数值字段，未返回记 `cost_unobserved_calls`，不估算。产品入口 `generate_draft()` 绑定 `<workspace>/budget.json`；预算拦截返回 `budget_exceeded` 且 `items=[]`，**不回退模板** |
| D4 | `explainprompt.py`：`schema_shape_errors()` / `ValidationContext` / `validate_output()`；`numrefs.py` 全文重写 | 对 `OUTPUT_SCHEMA` 递归校验 type/const/enum/required/additionalProperties/nested/minLength/minItems；新增 `fact_scopes/calc_scopes/allowed_codes` 与 `scope_of()`，`reference_scope_binding_valid` 要求 `(entity_id, period, unit_code)` 三元组属于**本条解释实际引用的某一条对象**；数字正则 lookbehind 改为 ASCII 词字符并加结构编号掩码，六位数字只有在 `allowed_codes` 中或有明确「代码/编号」语境时才作元数据 |
| D5 | `explain.py::record_review()` | 提交时重算 `compute_basis_hash(ws, task_id)`，与草稿 `basis_hash` 不一致则把草稿标 `stale`、人工决定保持 `pending` 并抛错拒绝复核；成功时记录 `basis_rechecked_at_review` 与 `test_double`。**不等接入 `report.py`** |

另：`tools/export_n5_assets.py` 同步变量表与检查分层说明，`docs/n5-prompt-v1.md` 重导出（新 SYSTEM_PROMPT）；`docs/n5-output-schema-v1.json` 内容未变但按运行时常量覆盖写出，前后 SHA-256 一致，见 `var/phase4b/n5-export-idempotence.txt`。

## 3. 新增测试首跑：两处失败分别定位到不同责任层

新增 `tests/unit/test_phase4b_contract.py`、`tests/integration/test_phase4b_flow.py`，并扩充 `tests/case/test_numrefs.py`、修正 `tests/integration/test_explain_flow.py::_output()`（口径绑定到实际引用事实，不再从全局集合各取第一个）。

**首跑 `2 failed, 54 passed in 3.80s`**（上一轮执行记录；修复前现象已重新复现并另存 `var/phase4b/pytest-new-tests-first-run.txt`；该文件因命令叠加 `-q` 不含计数行，计数以执行记录为准，不补写为原始日志）：

1. `test_total_cap_holds_across_fresh_runtimes` → `assert 'ok' == 'budget_exceeded'`。**产品缺陷**：两个 Runtime 在调用前各自 `BudgetLedger.load(空)`，r1 提交后 r2 仍持过期内存快照，`check()` 放行并在 `commit()` 用旧快照覆盖磁盘，持久上限在执行点失效。
2. `test_cjk_adjacent_unsourced_number_rejected_at_real_generation_entry` → `assert 'generated' == 'failed'`。**测试数据缺陷**：`215653` 正是夹具 `sample_601328_2026q3.json` 中已确认的营业收入值，属于 `allowed_values`；用它当「无来源数字」等于要求校验器误拦合法事实。不是产品回退。

修复：
- ① 在 `modeladapter.py` 增加 `BudgetLedger.refresh()`，`ModelRuntime.invoke()` 判定前与 `BudgetLedger.commit()` 写入前都在**执行点**重读磁盘；账本损坏由 `load()` 抛 `InvalidInput`，**不静默重置**。新增三条回归：并存 Runtime 不丢账目、执行点损坏账本 fail-closed、以及原有跨 Runtime 上限用例。
- ② 反例改用确实无来源的 `998877`，并新增配对正例 `test_cjk_adjacent_verified_value_is_not_overblocked_at_entry`，断言 `215653` 仍在 `allowed_values` 且真实生成入口返回 `generated`，防止「修漏扫」变成「过度拦截」。

> 诚实边界：`refresh()` 已验证**顺序调用与多个并存 Runtime**；跨进程**并发写**未加文件锁，不宣称互斥，列为未验证项（§7）。

## 4. 修复后对照探针

| 运行 | 结果 | 原始证据 |
|---|---|---|
| 修复前 | 5/5 `reproduced: true` | `var/phase4b/gap-probe-before.json/.txt` |
| 五处责任层修复后 | 5/5 `reproduced: false` | `var/phase4b/gap-probe-after.json/.txt` |
| 执行点重读修复后（最终） | 5/5 `reproduced: false` | `var/phase4b/gap-probe-after-refresh.json/.txt` |

最终关键观测：`stub_reused_by_real_mode=false`、`same_root=false`、`statuses_across_two_runtimes=["ok","budget_exceeded"]`、`mixed_scope_accepted=false`、`extra_keys_and_wrong_type_accepted=false`、`cjk_adjacent_number_missed=false`、`six_digit_number_auto_masked_as_code=false`、`review_accepted_on_old_basis=false`、`draft_status_after_review="stale"`。

## 5. 回归与计数（B 类，本机真实运行）

| 项 | 结果 | 原始证据 |
|---|---|---|
| 新增/改动测试定向回归（修复后） | **59 passed in 4.39s / exit 0** | `var/phase4b/pytest-new-tests-after-fix.txt` |
| 最终全量回归 | **554 passed in 275.82s / exit 0** | `var/phase4b/pytest-full-suite.txt` |
| collect-only 总数 | **554**（unit 230 / case 44 / integration 169 / property 5 / regression 67 / cli 39） | `var/phase4b/collect-counts.txt` |
| 新增用例构成 | `test_phase4b_contract.py` 36 + `test_phase4b_flow.py` 23 + `test_numrefs.py` 净增 4 = **63**；491 + 63 = 554 | 同上（分文件 collect 见执行记录） |
| N5 资产重导出幂等 | prompt / schema 前后 SHA-256 完全一致 | `var/phase4b/n5-export-idempotence.txt` |

**一次无效运行的如实记录**：首次后台回归两次均 `exit=1`，但进度条到 `[100%]` 且无失败用例、无 summary 行，输出末尾被环境层批量删除保护 `[SAFE_DELETE_BULK_CONFIRM_REQUIRED]`（pytest 系统临时目录 `garbage-*` 回收）截断。这不是产品测试失败，也不能算通过；改用工程内独立 `--basetemp` 重跑后才得到有效结果。原始无效日志当时写入同路径、已被有效重跑覆盖，未单独另存，说明见 `var/phase4b/pytest-invalid-env-run-note.txt`。两次 `exit=1` **不计入**通过数，也不与 554 相加。

历史计数：Phase 4A 最终 `491 passed`；Phase 3B.1 `377 passed`。各阶段分别绑定各自源码版本，**不相加**。

## 6. 变更文件与复现命令

**新增**：`tools/phase4b_gap_probe.py`、`tests/unit/test_phase4b_contract.py`、`tests/integration/test_phase4b_flow.py`、`docs/Phase4B.md`、`var/phase4b/*`。

**修改**：`src/finrisk/{explain.py, explainprompt.py, modeladapter.py, numrefs.py}`、`tools/export_n5_assets.py`、`docs/n5-prompt-v1.md`、`docs/n5-output-schema-v1.json`（覆盖写出，内容不变）、`tests/case/test_numrefs.py`、`tests/integration/test_explain_flow.py`、`build_manifest.json`、`README.md`；`Submission/00-CAPABILITY-REGISTER.md`、`00-INDEX.md`、`05-Iteration/versions.md` 与工作区记忆作必要同步。

```bash
cd "D:/Financial Agent/dev/finrisk"
P=.venv/Scripts/python.exe
# 五缺陷反例复现 / 修复后对照（另起标签，不覆盖历史快照）
$P tools/phase4b_gap_probe.py --out after-refresh
# 新增测试 + 全量回归；用工程内独立临时根，避开系统临时目录批量回收
BT=var/phase4b/basetemp-full-$(date +%s)
$P -m pytest --basetemp="$BT"
# N5 资产与运行时一致性（改提示词后必须重跑）
$P tools/export_n5_assets.py
# 源码 / docs 变更后重生成构建清单
$P -m finrisk.cli manifest build_manifest.json
```

## 7. 状态区分与未验证项

**已实现并实测（离线，B 类）**：五处责任层修复、反例探针前后对照、59 例新增/改动定向回归、554 例全量回归、N5 资产重导出幂等、构建清单重生成。所有「生成成功」均来自显式标注 `test_double=True` 的 `StubProvider`；预算测试用不联网的 `FakeRealAdapter`，不发起真实请求。

**未验证 / 未做**：
- HY4/TokenHub 官方协议（endpoint / model ID / 鉴权 / 请求响应 / 结构化输出 / 限额费用）未核实；`PROVIDER_MAPPINGS` 仍为空。
- 本机凭据来源、额度与费用预算边界、真实调用授权与调用数上限未具备；**真实 provider 调用数 0、费用 0、`real_call_verified=false`、`model_runtime_mode=off`**。
- 真实模型输出的语义支持、列明样本内容核对、正式人工独立验收未做；语义支持审阅仍 `unreviewed`。
- `BudgetLedger` 跨进程**并发写**未加文件锁，只验证顺序调用与并存 Runtime。
- 解释草稿尚未接入 `report.py` 正式导出/发布链路；T1 在线取数、极智平台 P1–P7、MCP C4、赛事语料接入、正式录片与一键打包均未做。
- 本轮未重新运行真实浏览器检查；3A/3B/3C.1 的 26/26、6/6、32/32 分别绑定各自执行器版本。

**明确不做**：不把适配器、提示词、测试替身或 WorkBuddy 自身模型算作产品接入；不把结构/数值检查冒充语义支持或人工复核；不把预算拦截后的空 `items` 用模板填补；不用测试数量代替产品覆盖结论。

## 8. 构建清单与停止点

`build_manifest.json` 在源码与 docs 定稿后重生成（原始输出 `var/phase4b/manifest-write.txt`）：

| 字段 | Phase 4A | Phase 4B |
|---|---|---|
| `source_hash` | `8543ffe762713785…` | `bff8a10b41481fdf…` |
| `docs_hash` | `58e7942b2138528b…` | 以 `build_manifest.json` 为准 |

> `docs_hash` 不在本正文写死：本报告自身位于 `docs/` 内，写死该值会让哈希再次变化，形成自指漂移；最终值以清单文件为准。

历史字段 `model_mode="none"` 保留，新增口径 `model_runtime_mode="off"`、`real_call_verified=false`、`prompt_version="n5-explain-v1"`、`schema_version="n5-explain-schema-v1"` 不变；`probe() == manifest` 全字段一致（`all_equal=True / diff={}`），`tests/unit/test_build.py` 与两份 Phase 4B 新测试合并定向复验 **66 passed / 4.54s / exit 0**。

**本轮到此停止**：五项责任层缺陷已复现、修复、复验并回归；仍停在 Phase 4A 的**真实调用阻塞点**。下一轮需用户先给出四类条件（官方协议文档、本机凭据的本地安全来源（只需环境变量名）、额度/费用预算边界、真实调用授权与调用数上限），才进入真实模型调用；不得凭猜测注册映射或发起调用。

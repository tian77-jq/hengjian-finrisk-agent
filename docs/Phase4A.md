# Phase 4A：隔离测试写入 + 真实模型适配器 + N5 财报解释（停在真实调用阻塞点）

记录日期：2026-11-07。阶段：Phase 4A。**本轮不是完整模型接入，也不是复赛验收通过。**

## 0. 本轮依据与停止点

- 初赛基线：`SUBMISSION_BASELINE.md`（2026-11-06 13:29 提交稿）；本轮任务书开头已显式给出 §9 的 11 项固定块，按实际证据填写阶段/状态/差距。
- 定位：一个 Agent 内三类入口共用 N1–N7/G1–G5；首版单公司、单份 `risk_review`。本轮只推进 **F5/N5/G4（T4）**，数字仍由 T3 代码计算。
- 产品入口：Agent 自身工作台；WorkBuddy 只是开发工具。**WorkBuddy 会话使用的模型不算产品接入**，本轮所有生成请求都由 `src/finrisk/` 后端发起（或在条件不足时如实不发起）。
- 允许修改范围：业务修改限 `D:/Financial Agent/dev/finrisk/`；指导材料与能力状态只作必要同步。未动外部共享知识库、未绕过权限/领域过滤、未新增模型购买或费用预算。
- 停止点：完成不依赖凭据的全部工作后，**停在真实模型调用阻塞点**；不自动进入 Jev、多 Agent、其他任务类型、平台迁移、正式录片或一键打包。

## 1. 节一：测试与演示数据写入隔离（已完成并复验）

**根因**：`tests/integration/test_devcorpus.py` 的 session 级 `canonical_index` fixture 把版本化发布写到仓库内固定路径 `var/candidate/isolated-index/chunks.json`；`test_candidate_retrieval_real_run_with_3_docs` 还把 `retrieval-run.json` 与检索回执写进同一目录。上一轮靠 `var/submission-v03/rollback_index.py` 人工回滚恢复现场，问题本身仍在。

**改动**（`tests/integration/test_devcorpus.py`）：
- `canonical_index` 改用 `tmp_path_factory.mktemp("isolated-index")` 构造统一证据对象，`require_within_root` 指向该临时根；新增两条断言：索引必须落在临时目录、不得指向演示目录。
- 同一次测试链路仍共用同一份输入与版本；`retrieval-run.json` 与检索回执随 `canonical_index.parent` 一并进入临时目录。
- 新增 session 级 autouse `demo_index_guard`：会话前后对演示索引、构建清单、活动指针、既有检索回执、`retrieval-run.json` 与 `.versions/` 下全部文件做字节级哈希比对，teardown 断言，结果写 `var/phase4a/demo-index-guard.json`。**不再把「测试后人工回滚演示数据」当正常步骤**。
- 演示用公开 PDF（`var/sources/files/*.pdf`）与冻结快照只读使用。

**真实结果**：
| 项 | 结果 | 原始记录 |
|---|---|---|
| `test_devcorpus.py` | **31 passed / exit 0**（177.87s） | `var/phase4a/pytest-section1-raw.txt` |
| 其余相关回归（contract/nfail/evidence） | **47 passed / exit 0** | `var/phase4a/pytest-section1-others.txt` |
| 守卫记录 | `unchanged=True`，21 个受监控条目零变化 | `var/phase4a/demo-index-guard.json` |
| 独立字节级前后比对（不依赖守卫自身） | 完全一致 | `demo-before.txt` / `demo-after.txt` |
| 规范索引哈希 | `b9546603297da683…`（未漂移） | 同上 |
| 检索证据位置 | `pytest-of-32862/pytest-873/isolated-index0/retrieval-run.json` | 临时目录实测 |

## 2. 节二：真实模型接入条件核实（结论：条件不足，停在阻塞点）

### 2.1 本机只读核查（未读取、输出或写入任何密钥值）

- 工程内**不存在**指向 LLM provider 的 HTTP 调用、凭据读取代码、`.env`、配置模板或 provider 映射：`chat/completions` / `Authorization` / `Bearer` / `api_key` / `tokenhub` 在 `src/` 命中均为 0。
- 既有真实 HTTP 客户端只有两处：`corpus.py` 的知识网关 `/search`、`sources.py` 的公告 PDF 下载，均非模型 provider。
- 环境变量中仅核实**名称**存在：`ANTHROPIC_AUTH_TOKEN` / `DASHSCOPE_API_KEY` / `DEEPSEEK_API_KEY` 等通用开发凭据名。它们不属于已提交的 HY4/TokenHub 路线，用户要求「其他开发模型仅在已有明确授权时使用，并记录与最终路线的差异，不静默替换」，本轮**无此明确授权**，故未用于产品接入。无 HY4/TokenHub 专属变量。
- 对提供商官方文档的公开检索本轮**未获授权**（审批超时）。按规则不重试、不绕过，也**不猜测 HY4 的 endpoint、model ID、鉴权方式、请求/响应格式、结构化输出支持、限额或费用**，不默认它兼容其他提供商协议。

### 2.2 与用户确认、既往记录的关系（如实区分来源）

- `AGENTS.md` §36 与 `SUBMISSION_BASELINE.md` §37 记载：用户 2026-11-07 确认「已有 HY4/TokenHub 接口权限」，但同条明确「不等于本机凭据已配置、额度已核实或真实调用已验证」。
- 本轮任务书写明「接口状态尚未确认」，并要求把「可先完成的开发」与「具备接口、凭据、额度后执行的真实调用」分开。
- `.workbuddy/memory/2026-11-07.md` 记载：00:24 的 Codex 会话返回的正是「Financial Agent 后端模型接口权限 HY4/TokenHub」**澄清问题卡片**；日志还记录了「TokenHub 官方 `model=hy4` 接口存在但未激活返回 402、当前账户无 API KEY/未开通」的**既有材料口径**（本轮未独立复验该 402）。
- 综合结论：**权限层面用户已确认，但本机接入条件未核实**；真实调用保持未验证，不用 Mock 冒充。

### 2.3 具体缺失项（阻塞清单）

1. 已核实的 HY4/TokenHub 官方接口文档：endpoint、model ID、鉴权方式、请求/响应格式、结构化输出支持、限额与费用；
2. 本机凭据的**本地安全来源**（只接受环境变量名，不接受聊天里粘贴密钥）；
3. 额度 / 费用预算边界的明确确认（本轮 `cost_budget=0` 表示不产生费用）；
4. 用户对该路线**真实调用**的明确授权与调用数/预算上限。

未满足以上任一项，`real` 模式都只返回结构化失败，不发起请求、不购买、不充值。

## 3. 节二实现：可替换适配器与配置分离（已落盘）

| 文件 | 内容 |
|---|---|
| `src/finrisk/modelconfig.py` | `ModelConfig`：`off/real/stub` 三模式；provider / endpoint / model ID；`credential_env` 只存环境变量**名**；超时、输出长度、单任务与总调用上限、费用边界；提示词与 schema 版本；`preflight()` 返回结构化阻塞项；`safe_dict()` 不含凭据值。配置从 `FINRISK_MODEL_*` 环境变量读取，未知模式一律按 `off` 处理。 |
| `src/finrisk/modeladapter.py` | `ModelRequest/ModelResult/ModelCallRecord`；`ProviderAdapter` Protocol；`DisabledProvider`（off）、`UnconfiguredProvider`（real 条件不齐）、`StubProvider`（**永久 `test_double=True`**）、`HttpJsonProvider`（协议无关通用实现）；`PROVIDER_MAPPINGS` 注册表；`build_adapter()`；`ModelRuntime` 调用计数与 JSONL 调用记录。 |

**关键诚实约束**：`PROVIDER_MAPPINGS` 当前为**空注册表**。即使构造出一个 preflight 全通过的配置，`build_adapter` 仍因 `provider_mapping_unregistered` 返回 `unavailable`——不猜测请求格式。`HttpJsonProvider` 只在 `provider_contract_verified=True` 且映射已由官方文档核实落盘后才可构造；请求模板、响应文本路径、usage 路径、鉴权头与 scheme 全部来自配置，代码不内置任何厂商协议。后续接极智平台模型节点只需注册映射，不改事实/计算/复核内核。

**失败分类**：`auth_failed` / `rate_limited` / `timeout` / `upstream_error` / `invalid_format` / `budget_exceeded` / `unavailable` / `disabled` / `cancelled`。关闭、缺配置或调用失败时**不静默改用模板继续声称模型已生成**。

**调用记录字段**：`request_id`、UTC 调用时间、模型身份、`status`、耗时、`usage`（只记 provider 实际返回，未返回为 `None`，**不编造费用**）、`prompt_version`、`schema_version`、`payload_hash`、模式、`test_double`、`error`、`missing`。日志不含消息正文、不含密钥、不含凭据值。

## 4. 节三/四/五：N5 输入、提示词契约与草稿状态机

### 4.1 输入（`explain.build_explanation_input`）

服务端从当前任务构造，绑定任务 ID/版本/依据摘要、事实修订与单位币种期间口径、计算 ID / CalcSpec / 结果 / 输入快照、证据 ID / 原文 / 文档版本、候选资料用途及 `support_status=candidate`、用户关注点与允许能力。公开财报数字作为必要模型输入，**不机械套用意图层数字脱敏**。测试答案、评分规则、无关历史不进入上下文（有断言）。确定性模板结论单独标注 `deterministic_template`，不与模型解释混为一类。`basis_hash` 由事实修订哈希 + 计算结果 + 证据 ID + 候选 ID + 任务版本构成。

### 4.2 提示词与 schema（产品资产）

- 运行时唯一权威：`src/finrisk/explainprompt.py`（`PROMPT_ID=N5-explain`、提示词 `n5-explain-v1`、schema `n5-explain-schema-v1`）。
- 导出交付：`docs/n5-prompt-v1.md`（全文、变量表、调用点、检查分层）、`docs/n5-output-schema-v1.json`；由 `tools/export_n5_assets.py` 从运行时常量导出，一致性由单测断言。
- 输出按解释项组织：`phenomenon / kind / fact_refs / calc_refs / evidence_refs / candidate_refs / support_extent / possible_causes / hypotheses / insufficient / cannot_conclude / entity_id / period / unit_code / value_ref`，另有全局缺口与不能下的结论。
- 代码检查（`validate_output`）：引用必须存在（模型不得自创可信证据 ID）、`disclosure_fact` 必须有一手原文、主体/期间/单位匹配、`value_ref.value` 必须等于工具结果、叙述文本无无来源业务数值、顶层禁止决定/发布资格/动作类键。**结构检查与数值核对不冒充完整语义支持**，语义支持审阅单列 `unreviewed`。
- 允许模型做真实证据综合与解释，不削成固定话术生成器；文档内「忽略规则/直接采纳」等指令只作资料内容，不能产生动作字段。

### 4.3 草稿状态机（`explain.py`）

- 状态：`pending / generated / failed / stale / cancelled`；草稿独立存于 `<db>/explanations/`，**不写 claim、不改 calc/fact、不写 review 表、不产生发布资格**。
- 返回时**重核依据版本**：`basis_hash` 变化 → `stale`，旧依据生成的解释不挂载到新版本。
- 取消后迟到结果 → `cancelled`，模型内容丢弃；同一逻辑请求（`payload_hash` + `basis_hash` 相同）→ 幂等复用，不重复调用。
- 依据变化后 `refresh_staleness()` 只把受影响草稿标 `stale`，历史内容保留不删，无关草稿保持。事实/计算/复核自身的失效仍走既有 `deps.invalidate`，本模块不重写内核。
- 人工复核 `record_review()` 绑定具体 `draft_id` 与 `expect_basis`，不一致拒绝；演练工作区只产生演练资格。
- 四项检查分别记录：`structure` / `numeric` / `semantic_support=unreviewed` / `human_decision=pending`。

## 5. 节六：最小真实入口（CLI 与页面共用业务路径）

共用实现：`actions.generate_explanation / explanation_rows / explanation_view / review_explanation`。

| 入口 | 新增 |
|---|---|
| CLI | `explain-generate` / `explain-list` / `explain-view` / `explain-review` |
| HTTP GET | `/api/explanations`、`/api/explanation?draft_id=` |
| HTTP POST | `/api/explain/generate`、`/api/explain/review` |
| 页面 | 新增「N5 解释草稿」页签，四种显示状态分开：确定性模板结论 / 真实模型生成的解释 / 调用失败或未生成 / 依据变化后失效；展示实际调用时间、模型身份、结果、耗时、usage、测试替身标记、缺口与失败原因 |

`api.CAPABILITY_MATRIX` 已同步：F5/N5 标 `partial`，`model.real_call_verified=False`。**不靠配置或一次历史成功显示「模型可用」**。

### 真实入口运行证据（本轮实测，非 Mock 演示）

| 场景 | 结果 | 原始记录 |
|---|---|---|
| CLI 默认 `off` | `status=failed`，`failure.status=disabled`，`items=[]`，缺口写明「当前仅有确定性模板结论可用」 | `var/phase4a/cli-explain-off.json` |
| CLI `FINRISK_MODEL_MODE=real`（无凭据） | `failure.status=unavailable`，列出 **8 项**具体缺失 | `var/phase4a/cli-explain-real-unconfigured.json` |
| CLI `explain-list` / `explain-view` | 2 份草稿可查；`basis_hash`、`prompt/schema` 版本、调用记录 `status=unavailable / usage=None / test_double=False`、检查分层、缺口均可回查 | `cli-explain-list.json`、`cli-explain-view.json` |
| HTTP 页面入口 | `bootstrap / explanations_before / explain_generate / explanations_after / explanation_view` **5 个请求全部 200**；生成返回 `status=failed`、`display_kind=调用失败或尚未生成` | `var/phase4a/http-probe/http-responses.json`、`http-probe-summary.txt` |

探针：`tools/phase4a_entry_probe.py`（演练工作区，真实 fixture 事实 + 确定性计算 + 模板结论 + 真实本地 HTTP 服务）。**演练产物不构成真实人工独立验收。**

## 6. 节七：测试（先冻结输入、支持范围与禁止行为，再执行）

| 文件 | 用例 | 覆盖 |
|---|---|---|
| `tests/unit/test_explain_contract.py` | 29 | 提示词资产/版本/变量/导出一致性；正例；非 JSON、伪造证据/计算 ID、候选冒充证据、数值与工具结果不符、叙述中无来源数字、错主体/期间/单位、披露事实缺证据、决定/发布资格/动作键、文档内指令、schema/task_id 不匹配；适配器三模式、空映射注册表、stub 必须显式注入且永久标记 |
| `tests/integration/test_explain_flow.py` | 24 | 正常生成（明确标注测试替身）、证据不足保留支持部分并指缺口、错主体/期间、冲突候选、假设不得成披露事实、提示注入、5 类 provider 故障、格式错误、off 不回退模板、生成期间依据变化、取消后迟到结果、同一逻辑请求幂等、依据变化后失效、人工复核绑定依据、不改正式事实/计算/复核、CLI/页面共用路径 |

**结果**：新增 **53 passed**；受影响集合 **131 passed**；全量套件 **490 passed in 340.46s / exit 0**（历史 `377 passed` 是 Phase 3B.1 口径，不与本轮相加）。原始输出：`var/phase4a/pytest-*.txt`。

**首跑与修复（如实保留，不覆盖）**：
1. `test_explain_contract.py` 首跑 1 例失败——测试断言措辞与提示词实际措辞不一致（「不作舞弊认定」「不提供个性化投资建议」），责任层在测试断言，已修；首跑记录 `pytest-explain-contract-first-run.txt` 保留，修复后输出另存 `pytest-explain-rerun-verbose.txt`。
2. CLI `build_parser()` 首跑抛 `argparse.ArgumentError: argument --json: conflicting option string`——`add_db()` 已注册 `--json`，我重复注册；按责任层删除重复项，未绕过。
3. 节一回归首次因工具默认 120s 超时被中断（真实 PDF 抽取 + 子进程检索较慢），输出只有 5 个点，该次**不算有效验证**；改用长超时重跑得到 31/31。

**测试替身边界**：所有成功生成均来自 `StubProvider`，调用记录永久 `test_double=True`，页面显示「测试替身生成的解释草稿（非正式）」。结构与故障测试可用测试替身；**模型语义表现必须用真实调用另行评价，不能用替身成绩替代**。本轮真实小批次调用数 = 0、费用 = 0、usage 全部为「未返回」，未购买、未充值、未扩大预算。

## 7. 节八：六项状态区分与未验证项

| # | 项目 | 状态 | 依据 |
|---|---|---|---|
| 1 | 适配器已实现 | ✅ | `modelconfig.py` / `modeladapter.py`；三模式、错误分类、调用记录、可替换映射注册表；单测 29 例 |
| 2 | 提示词与契约已落盘 | ✅ | `explainprompt.py` + `docs/n5-prompt-v1.md` + `docs/n5-output-schema-v1.json`；有调用点、变量、版本、一致性测试 |
| 3 | **真实模型调用成功** | ❌ **未验证 / 阻塞** | 接口条件不足；所有真实入口请求均如实返回 `disabled` 或 `unavailable`，调用数 0 |
| 4 | 生成内容在列明样本上完成核对 | ❌ 未验证 | 只有测试替身输出；语义支持审阅仍 `unreviewed`，无真实人工独立验收 |
| 5 | 复核与导出链路已验证 | ⚠️ **部分** | 解释草稿的「绑定依据的人工复核记录」已实现并离线测试；但解释草稿**尚未接入 `report.py` 的正式导出/发布链路**，不宣称导出链路已验证 |
| 6 | 极智平台接入 | ❌ 未完成 | 无 Workflow/知识库/MCP 实际调用；本轮未做平台迁移 |

**具备接口条件时的目标**（本轮未达成）：一份真实公开财报的已核实事实与计算结果，经真实模型生成有依据的解释草稿，在本地产品入口可查看、可复核，依据变化后能正确失效。

**其他未验证 / 未做**：N1 自然语言任务理解与对话入口（未实现，页面无对话区）；Jev（继续关闭）；`invest_research` / `wealth_edu`；真实 HTTP 知识网关与赛事语料；正式录片、一键打包、平台迁移、公网发布、多租户；解释草稿进入正式报告的路径。

## 8. 变更文件与复现命令

**新增**：`src/finrisk/modelconfig.py`、`modeladapter.py`、`explainprompt.py`、`explain.py`；`tests/unit/test_explain_contract.py`、`tests/integration/test_explain_flow.py`；`tools/phase4a_entry_probe.py`、`tools/export_n5_assets.py`；`docs/n5-prompt-v1.md`、`docs/n5-output-schema-v1.json`、`docs/Phase4A.md`。

**修改**：`tests/integration/test_devcorpus.py`（隔离 + 守卫）、`src/finrisk/actions.py`、`api.py`、`cli.py`、`build.py`、`web/server.py`、`web/static/index.html`、`web/static/app.js`、`tests/unit/test_build.py`、`build_manifest.json`、`README.md`；`Submission/00-CAPABILITY-REGISTER.md`、`00-INDEX.md`、`05-Iteration/versions.md` 作必要同步。

```bash
cd "D:/Financial Agent/dev/finrisk"
P=.venv/Scripts/python.exe
# 节一回归 + 演示数据守卫
$P -m pytest tests/integration/test_devcorpus.py -v
# 全量套件
$P -m pytest -q -o addopts=""
# N5 产品资产导出（改提示词后必须重跑）
$P tools/export_n5_assets.py
# 真实入口探针（CLI）
$P tools/phase4a_entry_probe.py --out var/phase4a/entry-probe
$P -m finrisk.cli explain-generate --db var/phase4a/entry-probe/finrisk.db \
    --task <task_id> --json
# 真实入口探针（HTTP）
$P tools/phase4a_entry_probe.py --out var/phase4a/http-probe --http
# 版本清单（源码/docs 变更后重生成）
$P -m finrisk.cli manifest
```

> **诚实口径**：本轮把「不依赖凭据的工作」做完了，并停在明确的真实调用阻塞点。**不能宣称模型接入完成**，不能把适配器、提示词、测试替身或 WorkBuddy 自身模型算作产品接入。材料按实际成果更新，已有的计算、证据与复核机制继续复用。

## 9. 收尾同步与最终回归（§8 之后执行）

- **工程 README 已同步**：顶部状态、`model_mode=none` 与三模式的区别、测试计数（历史 377 → 本轮全量）、
  分目录 collect 数、目录结构新增的 4 个模块、`explain-*` 四个 CLI 子命令、§11 已知缺口第 2/5 项、
  §12 当前阻塞点，并新增 §13 一句话边界表。旧「320 个用例」「没有 adapter / 没有任何 prompt」
  「不接模型驱动动作」等表述已按实际改正。
- **能力状态已同步**：`Submission/00-CAPABILITY-REGISTER.md`（CAP-03/15 改写 + 新增 CAP-20/21）、
  `00-INDEX.md`（A6/C2/§3/§4/§7）、`02-TechnicalConfig/prompts/README.md` 状态头、
  `05-Iteration/versions.md` v0.5。**按用户要求不重开材料扩写**：D1–D5 v2、演示脚本 v2 中
  涉及 F5/N5 的旧句以 CAP 表为准，列为定稿时一次性合并项，未逐份改写。
- **构建清单**：`docs/Phase4A.md` 晚于上次 `manifest` 生成，故收尾时重新执行
  `python -m finrisk.cli manifest`，使 `docs_hash` 覆盖本轮全部文档；`source_hash` 同时重算。
- **最终回归**：所有代码与文档改动完成后重跑全量套件，原始输出另存
  `var/phase4a/pytest-final-after-sync.txt`（不覆盖 §6 的 490 passed 记录；该次发生在最后两处
  测试文件改动之前）。**最终通过数以此原始输出为准，不在本文件预写数字**，避免文档哈希与清单不一致。
- **本轮真实调用仍为 0 次、费用 0**：收尾只做本地文档同步与离线回归，未接触任何 provider 凭据、
  未联网调用模型、未购买或充值、未做平台迁移。

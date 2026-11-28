# finrisk —— 财报核验与风险线索 Agent（1 内核 + 1.1 修复 + 2A 抽取 + 2B 复核导出 + 3A 工作台）

本目录是ECV2026金析财报核验组《财报核验与风险线索Agent》的本地实现，核心目标是：

> **2026-11-08 Phase 4J 离线补全（v0.15.1）**：补齐失败草稿的安全截断诊断、
> `scoped_only → read` 的受限候选映射及三入口审计回读；意图配置 `intent-cfg-3`、
> 产品问题版本 `jev-intent-depth-v5`，0.80阈值不变。输入字符/token粗估不证明1200足够，
> 历史截断也不足以证明契约必然过大。本轮真实模型外发0，新增语义质量待验证。
> 验证和首错见 [离线补全记录](docs/Phase4J-OfflineFollowup.md)。
> 最终全量953/0/0/0（UTF-8模式）；默认GBK下既有5例失败已在旧HEAD复现，未冒称已修。
>
> **2026-11-08 Phase 4J 检查点（v0.15，历史）**：把"失败归因"和"期间数字"两件事做实，并跑满本轮
> 9 次真实调用。① **离线外发守卫**：替换 `getaddrinfo`/`connect`/`connect_ex`，非回环在解析
> 与建连前阻断；关键修正是**先禁用代理**，否则连本机代理会被"回环放行"放出去（首版即因此真实
> 外发 1 次 401，已单列登记、不计入能力证据）。② **期间元数据契约**：新增 `periods.py`
> （`TrustedPeriod` 只由事实/计算/任务构造、`MetadataSpan` 四态 `sourced/ambiguous/unsupported/
> invalid`、`cover/exact/month` 三档匹配），修掉"`2025年同期`/`1-9月`/`2026年第三季度` 被误拦、
> `2099年9月30日` 与 `2099年99月99日` 被放过"的双向缺陷；校验策略升
> `output-validation-v4`。③ **Jev 验收路径纠正**：改走真实产品入口 `assistant-run`（旧路径不构造
> 清单，问题根本没发出去），六条真实判断 **3/6**；新证据表明**对象选择确实工作**（"只看第二项"
> 精确命中），失败在意图/澄清层，**未下调 0.80**。④ **真实业务链**：三份公开 PDF 与来源记录
> SHA 逐字节一致，隔离工作区抽取 11/11 字段、6 项确定性计算，11 条事实全 `confirmed_rule`、
> 人工复核 0。⑤ **真实生成三通道同一失败点**：DeepSeek×2、HY4×1 均在 `max_output_tokens=1200`
> 处 `finish_reason=length`，`reasoning_tokens=0`（思考确已关），换单项范围同样截断。
> **归因更正**：这些记录仅证明固定条件下截断，不能独立确定契约体积或模型行为是根因。
> 最终全量 **908 / 0 失败 / 0 错误 / 0 跳过 / 418.588s / exit 0**
> （871+4+16+9+8 逐项对上），`source_hash f6c94ec5…`、`manifest==probe()`。
> 语义支持、人工复核、正式纳入仍 0 / not_verified / pending，**无一条真实成功草稿**。
> 详见 [Phase4J.md](docs/Phase4J.md)；下方 871/856/852 为历史快照，不相加。

> **2026-11-08 Phase 4I 检查点（v0.14，历史）**：三件事各自落到真实入口——
> ① **I1 失败归因**：每次调用带只读 `triage_diagnostic`（source/status/http_status/
> model_identity/request_id/test_double/safe_message），451·401·429·超时·非JSON
> 归 `provider`、off/缺凭据归 `config`、路由与取消归 `policy`、有效响应但目标不明归
> `semantic`；同一份诊断贯通服务→CLI→HTTP→页面，服务故障不再与“用户没说清楚”同文案。
> ② **I2 手动范围**：N5 区可选「全部当前事实 / 指定事实」，提交真实 `fact_id`，auto
> 模式禁用手选；空选/未知/跨任务不默认整任务；切换任务清空、失败保留、刷新可见；
> 服务端返回请求/依赖/排除分列。另修 `period` 对象被当字符串拼接的显示缺陷。
> ③ **I3 有界真实核验**：Jev 1 次协议探针成功（上一轮 451 未复现）+ 6 次受限判断
> 真实外发（结构化命中 0/4，均卡未标定的 0.80 门槛 → 澄清）；DeepSeek 2 次真实生成
> 均被产品校验拦下（一次 `finish_reason=length` 思考预算耗尽，一次叙述含无来源日期
> 数字）；HY4 未调用、保护性门禁保留。合计真实外发 9 次、重试 0、跨模型升级 0。
> 最终全量 **871 / 0 失败 / 0 错误 / 0 跳过 / 346.933s / exit 0**，
> `source_hash e3e065b0…` 前后一致、`manifest==probe()`。
> 语义支持、人工复核、正式纳入仍为 0 / not_verified / pending。
> 详见 [Phase4I.md](docs/Phase4I.md)；下方 856/852 为历史快照，不相加。

> **2026-11-08 Codex 独立复验增量**：独立重跑起点 852 全量后，发现 NONE 声明复用路径仍未保存历史；现已与普通复用共用 `_record_reuse`。新增 4 条回归，修后全量 **856/0/0/0，331.339s，exit 0**，源码 `4a22a9fd…` 前后一致；独立黑盒 8 组通过，HTTP/CLI 回读及真实 Chrome 列表/详情/刷新已执行（离线替身，非模型质量或人工验收）。本轮真实模型外发 0，Jev 真实语义仍未验收。见 [独立复验与补修记录](docs/Phase4H-Codex-Independent.md)；以下 v0.13/v0.12 数字保留历史快照含义。

> **2026-11-08 历史检查点（F-01 后续增量，v0.13）**：独立复验发现的复用显示层缺陷
> 已修实——响应层复用先于生成状态判定，复用轨迹持久化并在草稿列表/详情显示
> 「历史复用 N 次」，首版草稿仍保留「由模型生成」的事实，幂等复用与零外发不变。
> 当前全量 **852 / 0 失败 / 0 错误 / 0 跳过 / 346.813s / exit 0**，
> `source_hash b06898d4…` 运行前后一致；隔离库自造替身独立复验 6/6 PASS；
> 本轮真实模型外发 0 次、费用 0。相邻集合首跑一次非稳定失败（预算子进程竞态，
> 完整 traceback 未留存、根因未确认）原始留档，登记为待授权 F-02、未修。
> [工程报告 §10](docs/Phase4H-ReviewFix.md)。下方 v0.12 的 847 / `be5cf7b1…`
> 为上一冻结版本的历史记录，不与本轮相加。
>
> **2026-11-08 检查点（Phase 4H，v0.12 历史）**：独立审查的三项责任层发现——READ 未服务端过滤、
> 缓存身份未绑定实际提示词/校验策略、同模型纠正链取消未覆盖 root/logical request——
> 已修实并接回 CLI/HTTP/页面入口。新增 `target-scope-v1`（受限 Jev 判断 → 代码裁定
> all/refs/unresolved → 服务端按对象 ID 过滤，请求/依赖/排除分列）、
> `prompt_contract_hash`/`validation_policy_version`/`correction_policy_version` 复用身份、
> 以及 logical/root/parent 取消链三处检查点。本轮最终全量
> **847 / 0 失败 / 0 错误 / 0 跳过 / 334.103s / exit 0**，
> `source_hash be5cf7b1…` 运行前后一致。同一真实公开季报快照的小批真实入口验证：
> CLI 局部 daily 与 HTTP 局部 deep(HY4) 草稿结构/数值通过、完全相同请求复用外发 0；
> 两轮真实网络外发 8 次（DeepSeek 5 / HY4 2 / Jev 1），Jev 自动自然语言入口真实端点
> 返回 HTTP 451、按 fail-closed 返回澄清，语义判断未验收；语义支持/人审/正式纳入
> 均为 not_verified / 0 / 0，费用 observe 未观测。[契约](docs/Phase4H-Contract.md)、
> [工程报告](docs/Phase4H-ReviewFix.md)。下文 Phase 4F 检查点及各阶段 644/778/818
> 等数字保留各自历史含义，不与本轮 847 相加；平台/MCP、真实人工独立验收、
> 自动路由阈值标定与正式录片仍未完成。

> **2026-11-07最新检查点（Phase 4F）**：三个后端均已从当前Windows用户凭据管理器完成真实API探针；DeepSeek官方另完成一项真实季报F5草稿（结构/数字通过，语义待审、人工待确认）。本轮外发6次，DeepSeek4/Jev1/HY4 1，自动重试0；失败记录保留，DeepSeek费用未知，其他目录价估计不是账单。完整schema缺失已在产品消息责任层修复，prompt升v2，门禁未放宽。凭据仅由后端固定目标读取，`tools/run_with_key.py --from-vault`不把Key放入环境/参数。默认配置仍off；无需具体金额预算，有限调用数和HY4显式门禁保留。[本轮报告](docs/Phase4F-VaultLive.md)与[非敏感回执](docs/phase4f-live-evidence.json)分别绑定调用时源码，最终回归结果见报告。下文阶段数字保留历史含义；自动公告查询、真实网关、极智平台和真实人工独立验收仍未完成。

> 把一份财报里披露的数字，变成**可追溯、可复算、可复核**的事实与计算，并把"哪一步没通过"
> 说清楚。

**这不是完整 Agent，也不是可上线的产品。** 已经做完的是领域对象、事实修订、状态存储、确定性计算、
事务与门禁（Phase 1）、六类硬缺口的定向修复（Phase 1.1）、**一份真实季报的本地 PDF
抽取闭环**（Phase 2A）、**人工复核与正式导出的闭环**（Phase 2B），以及
**本地 T6 工作台 + 发布资格隔离**（Phase 3A：正常/演练工作区、真实浏览器可操作、
产物资格显式标注）。Phase 4A 又落盘了**可替换模型适配器、N5 产品提示词/输出契约、
解释草稿状态机与本地入口**；Phase 4B 把用户复核指出的**五处服务端责任层缺陷**（输入资格筛选、
复用身份与工作区隔离、预算执行约束、输出契约与数字扫描、复核依据重核）逐项复现并修复，
见 `docs/Phase4B.md`；Phase 4C 把**三模型成本分工落成服务端路由门禁**（`routing.py`：
开发调试期一律经济档、HY4 默认拒绝需四门齐备），见 `docs/Phase4C-model-routing.md`。
此前Phase4C尚无真实调用的状态已由Phase4F更新：三个真实探针与DeepSeek单指标草稿已验证；不是通用质量或完整产品验收。
在线取数（自动公告查询）、RAG、极智平台迁移、公网发布仍未实现。

- 版本：`0.4.1-phase3b1`，schema `v4`（3B 见 `docs/Phase3B.md`；
  3B.1 见 `docs/Phase3B1.md`：缓存**实际字节**完整性三入口统一校验、
  检索客户端对齐真实知识服务契约、检索只读靠状态前后对照、
  浏览器取证绑定本次操作快照、外部接入候选变更包 `external_changes/`）；
  3C.1 见 `docs/Phase3C.1.md`；**4A 见 `docs/Phase4A.md`；4B 见 `docs/Phase4B.md`**）
- 运行时依赖：**零**（仅 Python 3.13 标准库；PDF 解析/字体映射/表格还原全部自写）
- 测试依赖：pytest、hypothesis（只在 venv 里，不进产品）
- 模型接入：构建口径仍记 `model_mode = none`（**真实 provider 调用尚未验证**）；
  另有运行时三模式 `off / real / stub`（`modelconfig.py`）、可替换适配器（`modeladapter.py`）、
  N5 提示词 `n5-explain-v1` 与 schema `n5-explain-schema-v1`。**默认 `off`，不静默降级到模板；
  `stub` 只用于离线测试且永久标 `test_double=True`；`PROVIDER_MAPPINGS` 为空，不猜测厂商协议。**
- 意图决策层：契约已定、**默认关闭**，只有 `DisabledDecider`（见 `docs/IntentDecision.md`）；Jev 本轮未接入
- 测试现状：**644 passed**（Phase 4D 最终全量回归，2026-11-07，**380.99s / exit 0**；原始输出
  `var/phase4d/pytest-full-suite-final.txt`）。Phase 4C 为 **591 passed**（`var/threemodel/pytest-4c-full-suite.txt`），
  Phase 4B 为 **554 passed**（`var/phase4b/pytest-full-suite.txt`），
  Phase 4A 为 **491 passed**（`var/phase4a/pytest-final-after-sync.txt`），
  历史 `377 passed` 是 Phase 3B.1 口径；各阶段绑定各自源码版本，**不与后续相加**；分目录 collect 数见 §4
- 浏览器检查：3A **26/26**（取证绑定本次操作快照）+ 3B **6/6**
  （本机 Chrome + CDP，脚本驱动，`docs/screenshots/`）
- 来源缓存：3 份真实公告已入 `var/sources`（目标报告与本地样例
  **字节一致**，见 `docs/phase3b_source_probe.txt`）；自动公告搜索（T1）未实现

---

## 1. 三条不能破的边界

| 边界 | 含义 | 落地位置 |
|---|---|---|
| 模型不算数 | 计算、状态、约束、证据关联由确定性代码负责；模型最多"理解/提议" | `calc/`、`gates.py` |
| 事实不可改，只能新增修订 | 值变了就加一版 `revision`，旧版永久保留 | `domain.py::FactRevision`、`store/repo.py` |
| 门禁不可绕过 | 导出判定函数**没有** `skip`/`allow_*`/`force` 参数，调用方无法传参放宽 | `gates.py::export_gate` |

---

## 2. 目录结构

```
dev/finrisk/
├─ README.md                  # 本文件
├─ pyproject.toml             # pytest 配置（pythonpath=src）
├─ requirements.lock          # 锁定测试依赖（无运行时依赖）
├─ build_manifest.json        # 构建清单（CLI 生成，含 source_hash / docs_hash）
├─ tools/dev_path.py          # 把 src 写进 venv 的 .pth，让 -m 能跑
├─ tools/probe_*.py           # Phase 2A 的只读探针（PDF 对象/文本/表格）
├─ tools/phase2b_gap_probe.py # Phase 2B：五类缺口的修复前复现（只读样例，只写临时库）
├─ tools/phase2b_drill.py     # Phase 2B：从空库开始只用 CLI 走完复核与导出
├─ tools/phase3a_gap_probe.py # Phase 3A：三处边界的修复前/后对照
├─ tools/cdp.py               # 最小 Chrome DevTools 客户端（标准库 WebSocket）
├─ tools/phase3a_browser_check.py # 真实浏览器 A–R 检查 + 截图
├─ docs/
│  ├─ DomainModel.md          # 标识、语义键、修订、四种权限、四种数字引用
│  ├─ Invariants.md           # F01–F10 + F11–F16 + F17–F22（Phase 2B）+ 检查位置 + 测试映射
│  ├─ Transaction.md          # 七步补丁协议、幂等、文件提交协议、补丁身份三分、两阶段导出
│  ├─ CalcSpec.md             # Decimal 规则、数字化、容差对象、SPEC-001~006
│  ├─ TestPlan.md             # 7 类测试 + Phase 1.1/2A/2B 增量映射（含 A–P 场景表）
│  ├─ EvidenceBaseline.md     # 样本页的既有事实基线（含对早期结论的更正）
│  ├─ Phase2A.md              # 本地 PDF 抽取闭环
│  ├─ Phase2B.md              # 人工复核与正式导出闭环（旧错映射、缺口复现、验收命令）
│  ├─ IntentDecision.md       # 意图决策层契约（Jev 等候选实现；默认关闭、不接模型）
│  └─ samples/                # 演练产物：草稿 / 正式报告 / 证据索引
├─ src/finrisk/
│  ├─ domain.py enums.py errors.py ids.py
│  ├─ numfmt.py               # 披露数字解析（Decimal only，表格修复，歧义拒绝）
│  ├─ numrefs.py              # 正文数字引用分类（元数据/结构号/未溯源）
│  ├─ calc/specs.py           # 容差对象 + 6 个计算规格
│  ├─ calc/engine.py          # 求值：缺项→实体→单位→币种→期间→公式
│  ├─ gates.py                # 5 层门禁 + 唯一发布判定 publish_reasons（含复核来源资格）
│  ├─ deps.py                 # 事实→计算→…→线索→复核 的失效闭包（唯一实现）
│  ├─ views.py                # 只渲染、不重算；语义相等 ≠ 字节相等
│  ├─ service.py              # Workspace 门面（唯一写入口，只吃 FactRef/CalcRef）
│  ├─ report.py               # 两阶段导出：plan → prepare → commit + current_status
│  ├─ intent.py               # 意图决策层契约（默认关闭，只记录不执行）
│  ├─ store/                  # SQLite schema v4 + 仓储 + 内容寻址文件区
│  ├─ api.py                  # 只读视图（CLI 与工作台共用，不含写函数）
│  ├─ actions.py              # 写操作（CLI 与工作台共用，同一套规则）
│  ├─ modelconfig.py          # Phase 4A：配置/凭据来源名/三模式/preflight
│  ├─ modeladapter.py         # 4A 适配器；4B：BudgetLedger 持久预算 + 执行点 refresh
│  ├─ explainprompt.py        # 4A 提示词/契约；4B：完整 schema 校验 + 引用口径绑定
│  ├─ explain.py              # 4A 草稿状态机；4B：资格筛选/复用身份/工作区隔离/复核重核
│  ├─ routing.py              # 4C：三模型成本路由门禁（角色/策略/decide_route/HY4 四门）
│  ├─ numrefs.py              # 4B：中文紧贴数字不漏扫；六位数字须有代码依据
│  ├─ web/                    # T6 本地工作台：回环 HTTP + 单页应用
│  ├─ tx/                     # 幂等、独立审计连接、七步补丁
│  ├─ pdf/                    # 零依赖 PDF：objects / fonts / text / tables
│  ├─ extract/                # spec / pipeline / persist / verify / render
│  └─ cli.py __main__.py build.py
└─ tests/                     # 644 个用例（2026-11-07 Phase 4D collect）
   ├─ unit/         302        # 含 N5 契约 29 例、4B 契约 36 例、4C 路由门禁、4D 派发/协议/预算 40 例
   ├─ case/          44        # 含 4B 新增数字扫描 4 例
   ├─ integration/  187        # 含工作台 HTTP、语料隔离、N5 任务流 24 例、4B 流 23 例、4C 流、4D 流 13 例
   ├─ property/       5
   ├─ regression/    67        # Phase 1.1 + 2A + 2B 抽取规则
   ├─ cli/           39        # Phase 2B/3A：全部子进程调用 CLI
   └─ fixtures/sample_601328_2026q3.json   # 人工核过的冻结事实（仅 Phase 1 使用）
```

> 规模（旧统计，仅作历史参考）：`src` 约 8300 行 / 38 个文件，`tests` 约 4400 行 / 31 个文件，
> `docs` 约 2400 行。Phase 4A 后文件数与行数已变化，**未重新统计，不把旧数字当当前值**。

---

## 3. 从零复现

前提：已有 Python 3.13（本机为 `C:\Users\32862\.workbuddy\binaries\python\versions\3.13.12\python.exe`，
运行时 `python -V` 报 3.13.14）。以下命令均在 `D:\Financial Agent\dev\finrisk` 下执行。

```bash
# 1) 建 venv（已存在可跳过）
"C:/Users/32862/.workbuddy/binaries/python/versions/3.13.12/python.exe" -m venv .venv

# 2) 装测试依赖（可用内网镜像；不装运行时依赖）
.venv/Scripts/python.exe -m pip install -r requirements.lock

# 3) 让 `python -m finrisk.*` 能找到源码（幂等，只写一个 .pth，不动全局 Python）
.venv/Scripts/python.exe tools/dev_path.py

# 4) 验证
.venv/Scripts/python.exe -m finrisk.cli probe
```

> 为什么不用 `pip install -e .`：本机 venv 是纯 3.13 环境、不含 setuptools，editable 安装要联网
> 拉构建后端。`tools/dev_path.py` 只往 venv 的 site-packages 写一行路径，效果等价、无网络依赖。
> 换机器时重跑第 3 步即可（`.pth` 里存的是绝对路径）。

---

## 4. 跑测试

```bash
cd "D:/Financial Agent/dev/finrisk"
.venv/Scripts/python.exe -m pytest
```

预期：`644 passed`（Phase 4D 最终全量回归；本机 **380.99 秒 / exit 0**，2026-11-07，
原始输出 `var/phase4d/pytest-full-suite-final.txt`）。
Phase 4C 为 `591 passed in 355.41s`（`var/threemodel/pytest-4c-full-suite.txt`），
Phase 4B 为 `554 passed in 275.82s`（`var/phase4b/pytest-full-suite.txt`），
Phase 4A 为 `491 passed in 241.55s`（`var/phase4a/pytest-final-after-sync.txt`），
历史 `377 passed` 为 Phase 3B.1 口径（本机 138 秒，2026-11-06），**各阶段计数不相加**。
分目录 collect 数（2026-11-07，`--collect-only -q -o addopts=""`）：

```bash
.venv/Scripts/python.exe -m pytest tests/unit          # 302
.venv/Scripts/python.exe -m pytest tests/case          # 44
.venv/Scripts/python.exe -m pytest tests/integration   # 187（工作台 HTTP + 来源缓存 + 语料隔离 + N5 任务流 24 + 4B 流 23 + 4C 流 + 4D 流 13）
.venv/Scripts/python.exe -m pytest tests/property      # 5
.venv/Scripts/python.exe -m pytest tests/regression    # 67
.venv/Scripts/python.exe -m pytest tests/cli           # 39（全部用 subprocess 调 CLI）
```

> 一次后台回归曾因环境层批量删除保护截断 pytest 收尾而 `exit=1`（无失败用例、无 summary），
> 不是产品测试失败也不算通过；改用工程内独立 `--basetemp` 重跑后取得上表有效结果，
> 说明见 `var/phase4b/pytest-invalid-env-run-note.txt`。

Phase 4A 的测试写入已隔离到 pytest 临时目录：`tests/integration/test_devcorpus.py` 的
`canonical_index` 用 `tmp_path_factory`，并有 session 级 autouse `demo_index_guard` 对演示索引、
活动指针、回执与 `.versions/` 做字节级前后比对（`var/phase4a/demo-index-guard.json`）。
**测试不再重建演示用索引，也不需要人工回滚。**

`tests/cli` 是"入口级"测试层：每个断言都通过 `python -m finrisk.cli …` 子进程完成，
不绕过入口直接调服务；预期数值只写在测试侧。
其中**工作区相关用例基座建的是演练库**（`--mode drill`）——脚本模拟人审只能发生在演练工作区；
"正常库拒绝脚本复核"由 `tests/cli/test_phase3a_workspace.py` 单独验证。

浏览器检查需要本机 Chrome/Edge：

```bash
.venv/Scripts/python.exe tools/phase3a_browser_check.py --out docs/screenshots   # 26/26
.venv/Scripts/python.exe tools/phase3b_browser_check.py --out docs/screenshots   # 6/6
.venv/Scripts/python.exe tools/phase3b_source_probe.py                           # 真实网络字节比对
.venv/Scripts/python.exe tools/phase3b1_gap_probe.py                             # 3B.1 修复后验证（11/11）
.venv/Scripts/python.exe tools/phase3b1_build_external_pkg.py                    # 重建外部候选变更包（外部只读）
```

它是**脚本驱动的浏览器操作**（CDP 点击 + 截图），不是真实用户独立验收；缺口见
`docs/Phase3A.md` §7 与 §12。

每个 property 用例的 docstring 都写了 `proves: … / does not prove: …`——
hypothesis 只证明"生成范围内成立"，不证明业务规则正确。

`tests/regression/test_phase2a_extract.py`、`tests/regression/test_phase2b_extract_rules.py`
与 `tests/cli/` 会读比赛材料目录里的那份真实季报（**只读**，不复制、不改写），因此依赖
`D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf` 存在。
其余用例不联网、不读比赛材料、不启动服务。

Phase 1 的用例仍用 `tests/fixtures/sample_601328_2026q3.json`（人工逐项核对过的冻结值）；
**Phase 2A / 2B 的用例不读它**，抽取结果只来自 PDF 字节，正式命令也不读 `tests/fixtures`。

---

## 5. 内部 CLI（自检用，不是产品入口）

```bash
.venv/Scripts/python.exe -m finrisk.cli probe            # 运行时探针：版本/哈希/解释器
.venv/Scripts/python.exe -m finrisk.cli smoke            # 样例闭环自检（临时库，跑完即删）
.venv/Scripts/python.exe -m finrisk.cli manifest PATH    # 写构建清单
.venv/Scripts/python.exe -m finrisk.cli initdb PATH      # 建库并打印表清单
.venv/Scripts/python.exe -m finrisk.cli extract PDF --db var/phase2b.db --out var/out
.venv/Scripts/python.exe -m finrisk.cli tasks   --db var/phase2b.db
.venv/Scripts/python.exe -m finrisk.cli facts   --db var/phase2b.db
.venv/Scripts/python.exe -m finrisk.cli claims  --db var/phase2b.db
.venv/Scripts/python.exe -m finrisk.cli review  --db var/phase2b.db --claim CLM-… \
        --decision accept --expect-version 1 --expect-basis <摘要> --reviewer me --source human
.venv/Scripts/python.exe -m finrisk.cli export  --db var/phase2b.db --kind draft  --out var/reports
.venv/Scripts/python.exe -m finrisk.cli export  --db var/phase2b.db --kind formal --out var/reports
.venv/Scripts/python.exe -m finrisk.cli reports --db var/phase2b.db
.venv/Scripts/python.exe -m finrisk.cli serve --db var/workbench.db --mode drill \
        --sample "D:/Financial Agent/ECV2026-财报核验风险线索Agent/data/601328_2026Q3.pdf"
.venv/Scripts/python.exe -m finrisk.cli explain-generate --db var/workbench.db --task TSK-… --json
.venv/Scripts/python.exe -m finrisk.cli explain-list      --db var/workbench.db --json
.venv/Scripts/python.exe -m finrisk.cli explain-view      --db var/workbench.db --draft EXD-… --json
.venv/Scripts/python.exe -m finrisk.cli explain-review    --db var/workbench.db --draft EXD-… \
        --decision pending --expect-basis <basis_hash> --reviewer me
.venv/Scripts/python.exe -m finrisk                        # 等同 probe 入口
```

**解释入口（Phase 4A）**：`explain-*` 与页面「N5 解释草稿」页签共用 `actions.py` 同一套业务路径。
默认 `off` 时 `explain-generate` **如实返回 `status=failed / failure.status=disabled / items=[]`**，
不会用确定性模板冒充模型结果；`FINRISK_MODEL_MODE=real` 且前置条件不齐时返回 `unavailable`
并列具体缺失项。真实调用前置条件、所需环境变量名、空 `PROVIDER_MAPPINGS` 与阻塞清单见
`docs/Phase4A.md` §2；产品提示词与输出 schema 全文见 `docs/n5-prompt-v1.md` /
`docs/n5-output-schema-v1.json`（由 `tools/export_n5_assets.py` 从运行时常量导出，勿手改）。

`serve` 起的是 **T6 本地工作台**（只监听 `127.0.0.1`，非回环地址直接拒绝启动）：

```bash
# 演练工作区：允许脚本模拟人审，产物显式标为演练样例
.venv/Scripts/python.exe -m finrisk.cli serve --db var/workbench.db --mode drill \
        --sample "…/601328_2026Q3.pdf" --label "样例季报 601328 2026Q3" --port 8765

# 正常工作区：正式报告只认 human 复核；脚本用 --source test 会被拒绝
.venv/Scripts/python.exe -m finrisk.cli serve --db var/workbench-normal.db --mode normal \
        --sample "…/601328_2026Q3.pdf"
```

打开 `http://127.0.0.1:8765/` → 点"导入样例" → 四个区域（任务 / 事实与证据 / 计算与结论 /
复核与导出）。停止用 `Ctrl+C`；干净会话 = 删 `var/workbench*.db` 与 `var/reports/`。

写命令（`fact-confirm` / `fact-revise` / `fact-reject` / `review`）一律要求
`--expect-version`；`review` 还要求 `--expect-basis`。版本或依据变了就返回退出码 4，
导出冲突返回 5，业务拒绝返回 3，用法错误返回 2。

导出（`export` / `--prepare-only --commit-snapshot`）必须先 `preview` 拿到
摘要与版本，再把 `--expect-digest / --expect-version` 原样带上——缺失、空白、
格式不对都会被拒，服务端不用最新状态替你补齐（Phase 3B 边界一）。

N2 来源缓存：`sources-fetch --url <已知公告URL> [--publisher … --period …]`
受控下载并验证（仅 http(s)、超时/大小/重定向受限、PDF 三道验证）；
`sources-list` 只读列出；`source-register --url …` 把已验证记录登记为任务文档。
没有公司名搜索——那是 T1，未实现。

`extract` 有三件事必须记住：它**只**产出待复核草稿（`review_events_created: 0`）；
它不会把 blocked 计算说成 applied；重复抽取不会覆盖人工决定（差异进 `fact_candidate`）。

`smoke` 用冻结夹具把「事实 → 计算 → 主张 → 复核 → 导出判定」整条链路跑一遍，
13 项检查全过才返回 0。它证明"串起来能用"，**不证明**抽取正确（夹具是人工核过的）。
当前输出：

```
spec      status                    result          expect
SPEC-001  applied                   2.8633          2.8633
SPEC-002A applied                   296.00          296.00
SPEC-002B applied                   0.3986          0.3986
SPEC-003  applied                   5.9665          5.9665
SPEC-004  applied                   8.0182          8.0182
SPEC-005  applied                199641.73       199641.73
结论：13/13 通过
```

`probe` 的作用是回答"现在跑的这一版到底是哪份源码"，用 `source_hash`（`src`+`tools`+`tests`）
和 `docs_hash` 标识，**不要求**"入口文件哈希 == 源码哈希"这种字面相等（Phase 1 无编译产物，
这点在 `build_hash_reason` 里写明）。

---

## 6. Phase 1 实际做到的事

| 能力 | 状态 | 对应测试 |
|---|---|---|
| 任务/文档/证据/事实/修订/计算/主张/复核的稳定标识与语义键 | 已实现 | `test_ids.py`(10)、`test_fact_model.py`(13) |
| 事实不可变修订、人工更正留原值、有效版查询 | 已实现 | `test_fact_model.py`、`test_store.py` |
| 四种权限分离（可落库/可算/可发布/可导出） | 已实现 | `test_gates.py`、`test_fact_model.py` |
| 披露数字解析（括号负、千分位、脚注、%、pp、元/股、倍；表格破损修复；歧义拒绝） | 已实现 | `test_numfmt.py`(20) |
| 确定性计算 SPEC-001/002A/002B/003/004/005/006 | 已实现 | `test_engine.py`(22)、`test_sample_601328.py`(7) |
| 容差对象化（`half_unit` / `propagated` / `UNDEFINED` 永不自动通过） | 已实现 | `test_tolerance.py`(7) |
| 5 层门禁 + 8 维支撑复核 + 导出判定（不可绕过） | 已实现 | `test_gates.py`(15) |
| 视图只渲染不重算；跨视图"语义相等/字节不等" | 已实现 | `test_views.py`(6) |
| 正文数字引用分类（元数据/结构号/未溯源） | 已实现 | `test_numrefs.py`(6) |
| 七步补丁：校验→暂存→重算→提交；越界回滚；下游失效传播 | 已实现 | `test_patch.py`(7) |
| 幂等键与载荷哈希分离、同键不同载荷冲突 | 已实现 | `test_patch.py`、`test_store.py` |
| 取消语义（取消后不可再提交；已提交数据不删） | 已实现 | `test_cancel.py`(5) |
| 文件提交协议 + 崩溃恢复（孤儿暂存/孤儿对象/失败/丢失） | 已实现 | `test_files.py`(8) |
| 审计独立连接（业务回滚不删审计） | 已实现 | `test_store.py` |
| 任务隔离（跨任务读写一律报错） | 已实现 | `test_isolation.py`(6) |
| 构建清单 + 运行时探针 + 内部 CLI 自检链路（probe/smoke/initdb/manifest） | 已实现 | `test_build.py`(7)、`test_engine.py` |

样本核对结果（`test_sample_601328.py`，全部来自手工核过的冻结值）：

- 经营现金流/净利润 = 212,631 / 74,262 = **2.863 倍**
- 扣非差额 = 74,262 − 73,966 = **296 百万元**
- 扣非差额占比 = 296 / 74,262 = **0.3986%**
- 2026 1–9 月收入同比 = (215,653 − 199,645) / 199,645 = **8.0182%**，披露 8.02%，差 0.0018 < 半个单位 0.005
- 2025 1–9 月收入推算 = 215,653 / 1.0802 = **199,641.73**，与披露 199,645 差 3.27，在传播容差 δ≈9.24 内
- 总资产增长 5.97% 与 (16,476,080 − 15,548,388) / 15,548,388 = **5.9665%** 差 0.0035 < 0.005

---

## 7. Phase 1.1：六类硬缺口的定向修复

做法统一是**先复现、再修复、再证明**：`tools/phase11_gap_demo.py` 在修复前跑出
`docs/phase11_gap_probe_before.txt`（每类缺口都能真实发生），修复后同一脚本输出
`docs/phase11_probe_after.txt`（同一调用路径全部被挡住）。回归测试 44 条，全部从服务入口触发。

| 缺口（修复前真实发生） | 修复 | 证据 |
|---|---|---|
| 未确认事实能算出 2.8633 并落库 | `run_calc` 只接受 `FactRef/CalcRef`，值/单位/期间/状态由服务端解析后过 `can_use_in_calc` | before #1 → after #1 |
| 伪造值 999999 被接受 | 同上，入口拒绝调用方自造的 `CalcInput` | before #2 → after #2 |
| 事实改版后"事实→线索"不失效 | `deps.invalidate` 闭包覆盖 `事实→计算→…→线索→复核` | before #3 → after #3 |
| B 依赖 A，A 改版但 B 没失效 | 计算→计算的传递闭包 | before #4 → after #4 |
| 二次复核撞 `review.review_id` 主键 | 复核改成事件序列（`review.seq`），`review_id` 含序号 | before #5 → after #5 |
| 两个任务导入同一 PDF 撞 `document.doc_id` | `doc_id` 加任务作用域 | before #6 → after #6 |
| 计算输入回读 `currency=''`、`period=0001-01-01`、`type=instant` | `calc_input` 存完整快照 + schema v2 非破坏迁移 | before #7 → after #7 |
| 不同 `idem_key` 的两次修改撞 `patch.patch_id` | 补丁身份三分（请求/对象/内容） | before #8 → after #8 |
| `revise_fact` 拿旧修订再改竟然成功 | `expected_version` 必填，服务不再"自动换成最新版本" | before #9 → after #9 |

其中第 7 项涉及 schema 变更：`SCHEMA_VERSION "1" → "2"`，用 `ALTER TABLE ADD COLUMN` 迁移，
不删库、不重建；旧行读出来标 `input_snapshot="legacy_incomplete"`，**不填 `date.min` 之类的哨兵**。

---

## 8. Phase 2A：本地 PDF 抽取闭环

命令（只读 PDF，结果落库 + 出两份文件）：

```bash
.venv/Scripts/python.exe -m finrisk.cli extract \
  "D:/Financial Agent/ECV2026-财报核验风险线索Agent/data/601328_2026Q3.pdf" \
  --db var/phase2a.db --out var/out
```

链路：`PDF 字节 → 对象层 → 字体/ToUnicode → 带坐标文本 → 表格（列带/表头/行块/单元格）
→ 数值规范化 + 字段级口径检查 → 证据与事实修订 → 规则确认 → 复用计算与发布门禁
→ Markdown + JSON 证据索引`。设计与边界见 `docs/Phase2A.md`。

实测（本机，2026-11-06）：24 页、未映射字形 0、未支持算子 0，十项字段全部抽到：

| 字段 | 值 | 单位 | 页 |
|---|---|---|---|
| 营业收入（累计） / 上年同期 / 单季 | 215653 / 199645 / 73310 | CNY_MM | 12 |
| 营业收入同比（披露） | 8.02 | PCT | 2 |
| 归母净利润 / 扣非归母净利润 | 74262 / 73966 | CNY_MM | 2 |
| 经营活动现金流量净额 | 212631 | CNY_MM | 2 |
| 资产总额（期末 / 上年末） | 16476080 / 15548388 | CNY_MM | 2 |
| 基本每股收益 | 0.79 | CNY_PER_SHARE | 2 |

计算复用既有六个规格，全部 `applied`：SPEC-001 2.8633、SPEC-002A 296.00、SPEC-002B 0.3986、
SPEC-003 5.9665、SPEC-004 8.0182（与披露 8.02 差 0.0018）、SPEC-005 199641.73（反算，仅作精度检查）。
线索复核后 `export_gate` 允许导出。

**边界**：确认状态只写 `confirmed_rule`（规则合格才确认），`confirmed_human` 只能由人给出；
用 `--no-rule-confirm` 跑一遍可以看到所有计算被门禁拒绝、库里 0 条 `calculation`——
这正是"未确认不许算"的证据。不支持扫描件、加密 PDF、对象流/交叉引用流 PDF、
Form XObject 内文字；嵌套子项的三行换行标签会与上一行标签部分合并（不影响十项核心字段）。

---

## 10. Phase 2B：人工复核与正式导出闭环

Phase 2A 只做到"抽取 + 计算 + 门禁"。Phase 2B 补的是**人能操作、结论能被拒绝、报告分资格**：

- **规则确认 ≠ 人工复核**：`review.source ∈ {human,test,rule,system,unknown}`，
  只有 `human`/`test` 能构成复核资格；`extract` 永远写 0 条复核事件；
- **状态如实传播**：适配层只转述内核 `status`，`blocked` 不会被包装成 `applied`；
- **重复抽取不覆盖人工决定**：人工确认/纠正/覆盖/拒绝的事实，重抽只记候选；
- **复核绑定用户看到的版本与依据**：`--expect-version` + `--expect-basis`，事务内校验；
- **结论按指标原子化**：`M-OCF-PROFIT` / `M-ASSET-GROWTH` / `M-REVENUE-YOY`，可单独拒绝；
- **正式报告由发布快照生成**：`plan → prepare → commit`，提交前重算摘要，状态一变就报冲突；
- **人工改值 ≠ 改写原文**：原文保留，`raw_mismatch` 标记，该链上的结论不进正式报告。

详细对照见 [`docs/Phase2B.md`](docs/Phase2B.md)；入口级回归在 `tests/cli/`（25 条，全部子进程）。

意图决策层（是否用 Jev 之类模型判断"用户想干什么"）**只定了契约、未实现、默认关闭**，
见 [`docs/IntentDecision.md`](docs/IntentDecision.md)。

---

## 11. 已知缺口 / 尚未验证（不要当成"已完成"）

**没做的（明确不在 Phase 1）**

2. **真实模型调用未验证（Phase 4B 后的准确口径）**。构建清单仍记 `model_mode=none`，
   但不再是没有 adapter / 没有 prompt：Phase 4A 已落盘 `modelconfig.py` / `modeladapter.py` /
   `explainprompt.py` / `explain.py`、`n5-explain-v1` 提示词、`n5-explain-schema-v1`
   输出契约、解释草稿状态机与 CLI/HTTP/页面入口；Phase 4B 又补齐五处服务端责任层约束
   （资格筛选、复用身份与工作区隔离、持久预算、完整契约校验、复核依据重核），全部离线实测。
   **缺的仍是真实 provider 调用**：HY4/TokenHub 官方协议未核实、本机凭据来源与额度/预算未确认、
   `PROVIDER_MAPPINGS` 为空，故真实调用数 0、费用 0、usage 全部「未返回」、`real_call_verified=false`。
   成功生成只出现在 `StubProvider`（永久 `test_double=True`），**不能算模型能力已验证**，
   WorkBuddy 会话使用的模型也不算产品接入。详见 `docs/Phase4A.md` §2 / §7 与 `docs/Phase4B.md` §7。
3. **抽取只覆盖一种版式**。Phase 2A 打通了本地 PDF → 单元格 → 事实的闭环，但只在**这一份**
   交行 2026Q3 季报上验证过；`WANTS` 里的期间键是"三季度报告"口径，中报/年报要另配。
   扫描件、加密 PDF、对象流 PDF、Form XObject 内文字均不支持（显式报错，不猜）。
4. **没有产品级入口**。Phase 3A 有了本地 T6 工作台（回环 HTTP + 单页），但**没有**在线取数、
   没有上传任意文件（只能导入启动时登记的样例）、没有登录、没有多租户、没有公网发布。
   请求保护（一次性令牌 + 同源 + JSON）只防"任意网页顺手改状态"，**不是身份认证**。
   `test_isolation.py` 与工作台的任务隔离都只在单进程/单用户语义内成立。
5. **HY4 真实调用、真实 HTTP 知识网关、赛事语料与极智平台知识库均未接入**。
   Phase 3C.1 已实测**本地隔离候选 CLI 检索**（真实公开开发语料 → `candidate`），
   但 `support_status=candidate`、语义支持未审；它是本地候选入口，**不是平台 P4 / 真实网关接入**，
   也不得把公开开发验证写成赛事知识库已接入。见 `docs/Phase3C.1.md`。
6. **只支持单公司、单报告、`task_type=risk_review`**。`invest_research` / `wealth_edu` 只在
   页面标为"复赛计划、尚不可用"，没有任何按钮能产出冒充完成的结果。

**做了但有边界（容易被误读的部分）**

7. **容差不是万能尺**。`half_unit` 只对"披露值 vs 自身重算"成立；`propagated` 依赖披露比例本身的
   精度假设。`UNDEFINED` 一律不自动通过，需要人工。
8. **门禁的布尔量不是语义证明**。`support_review` 的 8 个维度能说"哪一维缺证据"，**不能**证明
   "模型真的理解了这句话"。文档里已写明"布尔通过 ≠ 语义支撑成立"。
9. **文件协议不是崩溃安全保证**。它保证"崩溃后能识别出孤儿/失败/丢失并给出处置状态"，
   **不保证**断电、磁盘损坏、多写者并发下的正确性（`docs/Transaction.md` 明确列为非承诺）。
10. **property 测试的结论只在生成域内**。例如"差额可加性"证明的是代数恒等式，不证明业务上
    这个差额有意义。
11. **数字扫描器有边界**。Phase 4B 修掉了两处静态风险（中文紧贴数字漏扫、六位数字无条件当证券代码），
    但 `numrefs` 只能发现"正文出现了没有出处的数字"；同一数字在错误语境下出现时，
    扫描器**无法**仅凭文本判断语义支持（有专门用例标注这一点），也不冒充人工复核。
12. **银行业等特殊科目未覆盖**。`CalcSpec.md` 里已注明适用范围，Phase 1 只按通用制造业/交运
    口径验证。
13. **`confirmed_rule` 不是人工确认**。它是"规则判定合格"，可以进计算，但不等于人看过。
    对外话术里不能说成"已人工核验"。
14. **所有复核事件都来自脚本**。`smoke`、CLI 测试、演练库、浏览器检查里标为 `human` 的只有
    正常工作区里的手工操作；目前没有第二个人独立复核过，`reviewer` 是自由文本。
15. **并发多写者未验证**。单进程内有锁、SQLite WAL + 版本校验能挡"后写覆盖"，但没有压测，
    也没有多实例同时写的实验。
16. **浏览器只覆盖了部分场景**。I（两标签页各持旧版）、J（断网重试）、M（两任务同 PDF）
    的**交互**版本未做，只在 CLI/HTTP 层验证；P 在浏览器里是"预览→改复核→提交"的时间差版本。

---

## 12. 下一阶段（Phase 4C 后的当前阻塞点）

Phase 3A 把"导入 → 处理 → 复核 → 导出"搬到**本地真实页面**；3B/3C.1 补了来源缓存、
真实浏览器取证与公开开发语料的隔离候选检索；4A 把"不依赖凭据的模型接入准备工作"做完；
4B 把复核发现的五处服务端责任层缺陷复现、修复并回归；4C 把三模型成本分工落成
`routing.py` 服务端门禁（开发调试期一律经济档、HY4 默认拒绝需四门齐备），
**同样没有发起任何真实调用**。**当前挡在 F5/N5 前面的，是真实模型调用条件**：

1. API Key 的**本地安全来源**（只接受 `credential_env` 环境变量名，不把密钥贴进聊天/日志/仓库）；
2. 消费预算与调用上限（当前 `cost_budget=0`，不产生费用）；
3. 账号开通范围确认（HY4 权限 ≠ DeepSeek/Jev 已开通）；
4. 真实调用授权与调用数上限。

以上齐备后按**已核实协议**（`docs/Phase4C-model-routing.md` §1，2026-11-07 独立核实）
注册 `PROVIDER_MAPPINGS` 三套请求/响应适配器，再做首次真实调用。

齐备后才做：用一份真实公开财报的已核实事实与计算结果，经真实模型生成有依据的解释草稿，
在本地产品入口查看、复核，并验证依据变化后正确失效；同时留真实调用记录（usage 只记 provider
实际返回值，未返回即 `None`）。**在此之前不得宣称模型接入完成。**

并行但不扩范围的最小项：N2 自动公告查询（T1，未实现）、第二份结构不同季报的"抽不到如何报缺口"、
解释草稿接入 `report.py` 正式导出链路（当前草稿**未**接入）。

暂不铺开：Jev/多 Agent、`invest_research` / `wealth_edu`、OCR/多版式适配、多租户、公网发布、
极智平台迁移、MCP、正式录片与一键打包。这些都需要单独的任务书与预算。

---

## 13. Phase 4A / 4B 一句话边界（勿误读）

| 已落盘并离线实测 | 未验证 / 未做 |
|---|---|
| `off/real/stub` 三模式与配置分离、可替换适配器、调用记录、错误分类 | 真实 provider 调用成功（调用数 0） |
| N5 产品提示词 `n5-explain-v1`、schema `n5-explain-schema-v1`、导出一致性测试 | 真实模型语义表现、列明样本内容核对 |
| 解释草稿状态机（依据绑定 / stale / cancelled / 幂等 / 复核） | 语义支持审阅（仍 `unreviewed`）、真实人工独立验收 |
| 4B：服务端资格筛选 / 复用身份与工作区隔离 / 持久预算执行点 / 完整 schema 与口径绑定 / 复核重核 | 跨进程并发写账本（未加文件锁，不宣称互斥） |
| 4C：`routing.py` 成本路由门禁（经济档优先 / HY4 四门 / fail-closed）+ 真实入口接入 | 真实网络调用与语义表现 |
| 4D：NONE 分支零外发 / 身份矛盾派发前拒绝 / 三套协议适配器 / 预算预占对账 / Jev 意图契约 / 644 passed | Jev 答案字段精确映射与 HY4 schema 兼容性（待真实联调）；Jev 资料筛选/断言检查接入 |
| CLI 4 个子命令 + HTTP 4 个接口 + 页面「N5 解释草稿」页签 | 解释草稿进入正式报告 / 发布链路 |
| 测试写入隔离（临时目录 + 字节级守卫）、全量回归 644 passed | 极智平台 Workflow / 知识库 / MCP 实际调用 |

> 真实入口只验证到「失败/未生成」状态如实显示：`disabled`（默认 off）与 `unavailable`（real 缺条件）。
> 所有"生成成功"的离线用例都来自 `StubProvider`，页面标「测试替身生成的解释草稿（非正式）」。
> 原始证据与复现命令见 `docs/Phase4A.md` 与 `var/phase4a/`。

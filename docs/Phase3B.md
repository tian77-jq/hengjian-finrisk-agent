# Phase 3B：三个边界修复 + 公开来源缓存 + 语料契约（检查点交付）

时间：2026-11-06。版本：`0.4.0-phase3b`。schema 不变（仍为 v4）。

本轮按任务书执行：先补三个已指出的边界（§一），再做 N2 来源缓存（§二）、
公开语料与检索适配（§三/§四）。**RAG 真实接入停在外部变更检查点**（§三末段），
没有偷偷另写检索系统，也没有修改 AI-Knowledge-Base2 的任何代码。

## 1. 边界一：交互导出必须绑定用户实际看过的预览

**复现（修复前）**：`web/server.py::_export()` 用 `body.get()` 接收
`expect_digest/expect_version`，`report.prepare()` 只在参数存在时检查——
"传了旧预览会被拒"可证，但"不传也能导出"成立（服务端会用当前状态补齐）。

**修复（责任层在 report/actions，不在前端）**：
- 新增 `report.PreviewBinding`（digest + task_version + source），
  `PreviewBinding.parse()`：缺失/空白 → `PreviewRequired`；
  格式不合法（非 64 位十六进制、版本非整数/为负）→ `PreviewInvalid`；
- `prepare()` 只接受 `PreviewBinding`，不再吃裸参数；
- `actions.export_report()` 强制要求 preview；web `_export()` 用 `parse()`
  构造（400 回显明确提示，不用最新状态补齐）；
- CLI：新增 `preview` 子命令；`export` 必须带 `--expect-digest/--expect-version`；
  两阶段 `--prepare-only --commit-snapshot` 同样要求预览绑定。
  CLI 的授权语义：`preview → export` 两步就是"用户看过这次预览"，
  **没有**第三条不经预览的旁路，也没有 force/skip 开关。

**回归**：`tests/cli/test_phase3b_boundaries.py`（6 条：缺参/空白/非法格式/
缺版本/prepare-only/正例闭环）+ `test_web_workbench.py` 新增 4 条
（400 且失败不新增产物）。浏览器验证：页面真实发出缺预览字段的导出请求，
服务端拒绝并回显（3B 浏览器检查 B）。

## 2. 边界二：数值长度不再是业务角色

**复现（修复前）**：`intent._classify()` 把无单位两位以内整数一律当序号保留，
"净利润从60改成65" 的 60/65 会原样外发。

**修复（`intent.py`）**：
- 裸数字只有在**序号结构证据**下才保留："第"前缀、条目量词（项/条/步/款/
  章/节/期/轮/批/号/类）、顿号列表、括号收尾；否则保守按金额脱敏；
- 占位符按**语义类别 + 数值**共享编号（金额/比例/数量）：
  "60元"与"60%"异号（金额与比例不能被同一符号暗示等同）；
  "60元"与"60万元"同号但单位后缀各自保留；
  "74262"与"74,262 万元"仍同号（省略说法对得上）；
- "金额2026元"有货币单位 → 即使是年份形状也脱敏；
  裸四位 19xx/20xx 仍按年份保留（格式性强，任务书样本"2026年"带单位）；
- 每次保守脱敏记入 `redaction.losses`（随 `minimize()` 输出可观测）：
  "无单位的裸数值按金额保守脱敏（可能实为序号或计数，结构证据不足，不猜）"。
- 无真实模型，本轮只报告契约与数据处理测试（不声称"金额已全面脱敏"）。

**回归**：`test_intent_contract.py` §10 新增 7 条（60改65、序号结构、
2026元、金额vs比例、同值同类共享、省略说法对齐、losses 可观测）。

## 3. 边界三：头尾截断重叠不再重复原文

**复现（修复前）**：`_cut()` 在头窗与尾窗重叠时直接 `head + tail` 拼接，
重叠部分写两遍；"刚超过预算 + 尾部否定"的常见输入必中。

**修复（`intent.py::_cut`）**：
- `overlap = limit + len(tail) - len(text) >= 0`（两窗覆盖/接上整段）→
  直接返回原文，记录 `reason="tail_window"`、`kept == original`；
- 尾窗完整落在头窗内 → 保留 head 即保住尾部（`budget` 记录）；
- 不重叠 → `head + …（中间省略 N 字）… + tail`，N 精确、
  `kept_chars = limit + len(tail)` 不含提示文字；
- 中间被截掉的否定照样可能改变语义——只如实记录，
  不因尾部保留否定词就宣称指令完整。

**回归**：§11 新增 4 条（刚超预算整段保留、重叠不重复、不重叠省略范围
准确、中间否定如实标 budget）。

## 4. N2：已知公告来源 → 可核验缓存（`src/finrisk/sources.py`）

范围：输入**已核实**的公告 URL + 元数据 → 受控下载 → 真实内容验证 →
内容寻址缓存 + 版本化记录。**不做**自动公告搜索（T1 仍未实现）。

- 记录字段：原始 URL、实际下载 URL、发布主体、标题、公告 ID、披露日期、
  报告主体、期间、获取时间、大小、SHA-256、页数、核验状态、版本、
  上一版本摘要、notes。元数据没给就 `null` + notes 标"未提供，记录为未核实"，
  不从文件名猜。
- 下载：仅 http(s)、超时/大小上限（默认 64MB）/重定向上限；
  验证三道：`%PDF` 魔数、`%%EOF`、本地解析器实际打开取页数——
  HTTP 200 或扩展名不算数；失败标 `failed:<原因>`，字节仍缓存但不许登记。
- 原子写：文件与记录均 tmp + `os.replace`；失败不留半文件。
- 幂等与版本：同 URL 已验证 → 回读（`cached=True`）；`--force` 重取；
  内容变化 → version+1、记 `previous_sha256`、旧字节保留；
  内容没变 → 版本号不变，notes 记"force 重取：内容与上一版本字节一致"。
- 登记进任务：`actions.register_cached_source()` 只接受 `verified_pdf`
  的记录，复用 `import_document` 的 sha 去重；登记不改变任何复核/发布状态。
- CLI：`sources-fetch / sources-list / source-register`。

**真实网络证据**（`tools/phase3b_source_probe.py` → `docs/phase3b_source_probe.txt`）：
巨潮 `finalpage/2026-10-31/1225650048.PDF`（交行 2026Q3）下载成功，
24 页、`verified_pdf`、sha256 `442abf9f2b92f22a…` 与本地样例
**字节完全一致**（byte-identical = True）。
范围声明写在探针输出里：这只证明已知 URL 的取数与比对能力。

**回归**：`tests/integration/test_sources_cache.py`（10 条，本地 HTTP 服务，
不依赖外网）：正常下载、重试回读、同 URL 内容变化（新版本 + 旧字节保留）、
非 PDF 拒绝、超时、协议拒绝、大小超限、元数据缺失如实标注、
未验证记录不能登记、同字节 force 重取不加版本。

## 5. 公开开发语料与检索适配（`src/finrisk/corpus.py`）

**只读核对了 `D:/AI-Knowledge-Base2`**（未改其代码），结论：
- `KnowledgeDomain` 是硬编码 Literal：phiheritage / ningxia_culture /
  ningxia_travel / mathematical_modeling / research / cement_industry /
  medical_vision——**没有金融/财报域**；
- `hybrid_retrieval_v2` 是离线确定性实现（BM25/TF-IDF，内存态，
  从不调 provider）→ 无在线模型费用风险；
- knowledge_api **没有入库端点**（无 ingest/upload/index POST），
  索引路径固定，无项目级隔离参数。

**结论：接入金融域必须修改外部受保护代码 → 按任务书停在外部变更检查点。**

本轮交付的替代物（不是凑闭环）：
1. **语料清单** `docs/corpus_manifest.json`：3 份真实公告
   （目标报告 2026Q3 + 对照 2026H1 半年报 + 对照 2025Q3 同比基数），
   每份绑定一手 URL、sha256、公告 ID、披露日期、角色
   （target_report / comparison）。主体区分对照（他行同期季报）未取得——
   巨潮与上交所接口对工行/中行 2026Q3 查询返回 0 条，缺口如实写在清单 note。
   `load_manifest(…, cache=…)` 逐份核对清单与缓存 sha，漂移即拒绝。
2. **候选证据契约** `CorpusHit`：support_status 恒为 `candidate`
   （构造"verified"直接抛错）；pending 默认含"语义支持"待核验项；
   必须可定位（doc_key + chunk_id 不可缺）。
   【3B.1 更正】当时以 `hits_are_read_only()` 空函数作为"检索不改状态"的
   证明——该函数对调用链副作用零证明力，**已删除**；只读改由真实检索入口
   前后业务状态对照测试证明（`docs/Phase3B1.md` §3）。
3. **知识网关客户端** `KnowledgeGatewayClient`：面向 knowledge_api
   `POST /search` 的只读适配，域与证据类型如实发出、拒绝如实带回
   （422/不可达都进 `SearchOutcome.error`），**不做本地关键词兜底、
   不绕过 Gateway**。
4. **工作台"来源与语料"只读区**（新 tab）：语料范围与版本、检索状态
   （如实显示"未接入 + 原因"）、来源缓存表（标题/主体/期间/核验状态/
   sha/页数/一手 URL）。

**回归**：`tests/integration/test_corpus_contract.py`（7 条）+
web 2 条（空状态如实、真实记录 + 清单校验通过）。
**浏览器**：`tools/phase3b_browser_check.py` 6/6
（导入 → 缺预览导出被 400 拒绝 → 来源区 3 份真实公告 → 检索未接入如实显示
→ 语料范围 v0.1.0 → 无 JS 错误）；截图 `docs/screenshots/12-sources-panel.png`。

## 6. 测试与验证汇总

| 层 | 结果 |
|---|---|
| 全量 pytest | 358 passed（含新增：边界一 10、边界二 7、边界三 4、来源缓存 10、语料契约 7、web 6） |
| 3A 浏览器回归 | 23/23（连续两次；修复了脚本里 D1/D2/N3 的竞态读取——产品代码未动） |
| 3B 浏览器检查 | 6/6 |
| 真实网络探针 | 巨潮公告 24 页 verified、与本地样例 byte-identical=True |

## 7. 分项报告（任务书 §七）

1. **来源缓存是否真实完成**：是——真实下载 3 份公告（含 1 份与本地样例
   字节一致比对），版本化、原子写、验证三道门都有回归。
2. **公开开发语料是否实际入库**：否——外部知识库无金融域且无入库端点；
   已交付清单（3 份真实资料）+ 漂移校验，入库本身停在外部变更检查点。
3. **现有检索服务是否实际调用**：否——未启动外部服务；
   契约以只读代码核对 + 客户端契约测试（含 422 fail-closed 分支）为据。
4. **返回证据是否可定位**：本轮只完成了客户端契约的**初步形状**
   （CorpusHit 强制 doc_key+chunk_id）；【3B.1 更正】当时的客户端按
   自造字段形状（source.file/id）解析，与真实服务契约（source_file/
   chunk_id）不兼容，真实形状下直接抛错——"契约层完成"表述过度，
   已按真实契约重写并补真实形状正反例（`docs/Phase3B1.md` §2）。
   真实检索返回仍未发生。
5. **语义支持采用何种方法核验**：未核验——检索结果一律 candidate，
   pending 明示；本轮无任何"自动核验"声称。
6. **模型生成是否验证**：未发生（HY4/Jev 均未接入）。
7. **真实人工是否验收**：否——浏览器检查仍是脚本驱动。
8. **赛事资料是否接入**：否——用途标记（public_dev / competition）与
   清单结构已留好，切换=换清单，未声称任何赛事入库。

## 8. 停止点

按任务书停在公开资料检索与证据闭环的检查点。外部变更检查点所需的
最小变更差异（供后续审批）：在 `models.py` 的 `KnowledgeDomain` Literal
与 `main.py::_matches_domain` 增加金融域（建议 `financial_report`）、
`config/evidence_types.yaml` 增加对应证据类型、提供入库路径或项目级
独立索引参数。未做：真实模型、平台迁移、公网部署。

【3B.1 更正】"索引路径固定、无项目级隔离参数"表述**过强**：
`search_docs.py` 原生支持 `--chunks`（过 runtime_gate），`INDEX_FILE` 只影响
/health 而不影响检索。收窄后的调用链审计与候选补丁见
`external_changes/README.md` 与 `docs/Phase3B1.md` §5。

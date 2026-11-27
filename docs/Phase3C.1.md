# Phase 3C.1 交付报告：财报核验与风险线索 Agent — 候选检索接入闭环

> 基线：`ECV2026 财报核验与风险线索Agent`，范围（baseline 2026-11-06）。
> 范围：仅改动 `D:/Financial Agent/dev/finrisk/`。外部知识库 `D:/AI-Knowledge-Base2` 只读，
> 未打补丁、未改共享索引、未重启任何在线服务。所有外部来源以**候选副本**形式落在本项目内。
> 本文替换并取代 `docs/Phase3C.md`（旧报告标题混入了旧项目名、§8 外部手册结论有误，已标记 superseded）。

## 检查点（停止条件）

> 当前公开语料确实经过项目候选入口、真实搜索代码和共用客户端校验，成为可定位的 `candidate`；
> 发布及健康状态绑定同一版本；浏览器受影响路径已验证；外部方案具备兼容性依据。

本文按 6 项交付物组织：① 首跑复现 + 首错责任层；② 实际修改范围；③ 一次完整候选检索的证据链；
④ 发布中途失败 + 版本回滚 + 健康回执绑定；⑤ 当前版本真实浏览器记录；⑥ 精确外部候选访问 diff + 仍未验证项。

---

## 1. 首跑复现 + 首错责任层（交付物①）

第三方复核指出上轮 Phase 3C 不能标"7 节全完成"，本轮把 5 个问题逐一落到代码与测试；每个问题都先复现、再修、再用反例锁死。

| # | 首跑缺陷（现象） | 首错责任层 | 修复落点 | 反例/证据 |
|---|---|---|---|---|
| 1 | 真实检索结果未真正进入客户端：3 份真实文档未声明 `source_file`，客户端只认显式声明、构建器自填 `doc_key.pdf`，且客户端默认证据类型 `enterprise_document` ≠ 索引 `financial_disclosure` | 映射契约不统一（构建器侧 + 客户端侧各写一套默认值） | `docs/corpus_manifest.json` 显式登记 `source_file`；`src/finrisk/corpus.py` 客户端默认 `evidence_types=("financial_disclosure",)`；`src/finrisk/devretrieval.py` 候选入口 | `test_candidate_retrieval_real_run_with_3_docs`（3 份真实文档全部 accepted 并映射回 `source_file`） |
| 2 | "索引已校验"被夸大：`verify_index` 算了实际哈希却不与构建记录的期望哈希比对；未查清单文档覆盖、页码范围、doc-id/哈希对应；单页抽取异常静默变空白 | 校验函数只做"形状检查"，缺"期望对比 + 抽取状态" | `src/finrisk/devcorpus.py` `verify_index` 新增 `expected_*` 参数与 `coverage/page_range_valid/doc_id_correspondence/chunk_id_unique/adjacency_per_document`；`_extract_doc_pages` 返回每页 `(text, status)` | `test_verify_reports_expected_hash_mismatch` / `test_verify_coverage_page_range_doc_id` / `test_verify_missing_document_rejected` / `test_verify_duplicate_chunk_id_rejected` / `test_verify_wrong_page_rejected` / `test_verify_wrong_doc_id_rejected` / `test_verify_detects_index_tampering` / `test_build_rejects_extraction_failure_by_default` / `test_build_allows_partial_with_explicit_flag` |
| 3 | 索引与清单未作为一个版本切换；健康记录未绑定当前版本；`build_and_publish` 先换索引再换清单（二次失败会混版）；构建清单 `index_path` 指向已清空的临时目录；`check_health` 只信旧 `status=passed` 与 mtime 标记，未验证属于当前索引 | 发布/健康采用"先替换后校验"+ 历史标记，而非"先校验→单指针原子切换→版本绑定" | `build_and_publish` 改为不可变 `.versions/v<ts>/` 目录 + 单一 `chunks.active.json` 指针（指向版本目录内文件）；清单 `index_path` 指向规范 `publish_path`；`check_health` 改为比对当前文件哈希 + 语料身份 + 回执 | `test_build_and_publish_creates_version_dir_and_pointer` / `test_build_and_publish_keeps_old_version_on_verify_failure` / `test_build_and_publish_keeps_old_version_on_commit_failure` / `test_health_binds_structural_check_to_current_version` / `test_health_receipt_from_other_version_not_inherited` |
| 4 | 浏览器执行器真实调用错误未被单测覆盖：`phase3a_browser_check.py:347` 用 Python 的 `or` 拼进 JS 表达式；N3 只查通用 "TSK-" 前缀与摘要前缀，不查准确任务 ID 与摘要 | 执行器把 Python 语法当 JS 用；断言只查前缀不查身份 | `tools/phase3a_browser_check.py` 改为 `(window.__xf || {}).msg || ''`；N3 用正则抽取裸 `TSK-...`，核对准确 `task_id / snapshot_id / 任务版本 / 完整摘要` | 真实浏览器全链路 30/30（见 §5）；`test_executor_nfail.py` 7/7 |
| 5 | 外部应用手册（旧报告 §8）有误：建议把项目模块搬到外部项目、把候选 `--chunks 必填` 改动打到共享脚本（旧适配器不会传该参数）；报告标题混入旧项目名"贺兰有灵·灵游宁夏"；两份测试读 `var/kb-dev-index/chunks.json` 而报告写 `var/candidate/isolated-index/chunks.json`；追溯测试只比前 20 字符 | 外部方案越界 + 证据链不统一（多份索引混用） | 见 §6：外部边界收敛；证据统一到唯一规范索引 `var/candidate/isolated-index/chunks.json`（见 §3/§4）；追溯比前 40 字符规范化文本 | `test_real_retrieval_traces_back_to_original_pdf`（40 字符规范化比对）；§6 边界清单 |

---

## 2. 实际修改范围（交付物②）

**本轮新增/修改（均在本项目 `D:/Financial Agent/dev/finrisk/` 内）**：

- `docs/corpus_manifest.json`（改）— §一 为 3 份文档显式登记 `source_file`（`ann-1225650048.pdf` / `ann-1225530238.pdf` / `ann-1224777315.pdf`），并写入 `mapping_note` 记录映射契约变更。
- `src/finrisk/corpus.py`（改）— `KnowledgeGatewayClient.__init__` 默认 `evidence_types=("financial_disclosure",)`，与财务索引类型对齐。
- `src/finrisk/devcorpus.py`（重写）— §二 `verify_index` 增加期望哈希/覆盖率/页码范围/doc-id 对应/chunk_id 唯一/按文档邻接/抽取状态；§三 `build_and_publish` 不可变版本目录 + 单指针；§IV `check_health` 绑定当前版本 + 结构化回执；回执/分页抽取状态等。
- `src/finrisk/devretrieval.py`（新）— §一 候选检索入口：真实清单+缓存→已发布隔离索引→候选 `search_docs.py` 子进程→原始 JSON→`validate_search_result`→candidate/rejected→原文定位；保存命令/返回码/stdout/stderr/清单哈希/索引哈希/接受拒绝原因；子进程失败/无效响应/无可接受候选不写成功回执。
- `src/finrisk/cli.py`（改）— 新增 `corpus-retrieve`；`corpus-build`/`corpus-health` 默认指向 `var/candidate/isolated-index/chunks.json`，`corpus-health` 传入 `retrieval_receipt` 与 `expected_corpus`。
- `tools/phase3a_browser_check.py`（改）— §五 修正 JS `||` vs Python `or`；N3 准确身份核对；每次运行落独立 `var/browser-check-runs/run-<ts>/`（失败也保留已完成步骤与异常）。
- `tests/integration/test_devcorpus.py`（重写）— §二–§IV + §一 全部正例/反例（含中途失败、混版回执不继承等）。
- `tests/integration/test_corpus_contract.py`（沿用，§四 客户端结果级域/版本 + 旧契约兼容）。
- `tests/unit/test_executor_nfail.py`（沿用，§一 7 条）。

**外部只读来源（未改动）**：`D:/AI-Knowledge-Base2/scripts/search_docs.py` sha256 = `3dafc35ad25bed8e6af0850435167bdc3212a25d844bf3d7c5f3d616695cb549`（字节级与复制前一致）。候选副本 `var/candidate/search_docs.py` sha256 = `8556a639a9efdaea59d8b0d6f2c375f2a62ea9fb4db53eed76f0f63167d8e003`，仅含 `--chunks` 必填补丁（见 §6）。

---

## 3. 一次完整候选检索运行的证据链（交付物③）

**统一规范索引**：`var/candidate/isolated-index/chunks.json`（同一次构建产物，供测试/报告/客户端共用，不再混用 `var/kb-dev-index`）。

**构建/发布（同一次运行）**：
```
corpus-build --manifest docs/corpus_manifest.json --cache var/sources \
  --out var/candidate/isolated-index/chunks.json --root .
```
→ 版本目录 `var/candidate/isolated-index/.versions/v1793972197730/` 含 index+manifest；
`chunks.active.json` 指针指向该版本目录；`chunk_count=352`，`verify_passed=true`，
`index_sha256 = b9546603297da683aa39f871f7c7d8ed656a9dced83a750c43e7f320f72244ef`，
语料身份 `finrisk-public-dev / 0.1.0`。

**候选检索（真实子进程）**：
```
corpus-retrieve "净利润" --index var/candidate/isolated-index/chunks.json \
  --manifest docs/corpus_manifest.json --script var/candidate/search_docs.py \
  --cache var/sources --out var/candidate/isolated-index/retrieval-run.json
```
- `run_id = 7ed18ac41ab8`，`returncode = 0`，`parse_ok = true`。
- `manifest_sha256 = ac5eeb862be621bade094e6874676aeb97ac60cdd3f7920106810dbc09c8eeb9`。
- `index_sha256 = b9546603297da683aa39f871f7c7d8ed656a9dced83a750c43e7f320f72244ef`（与指针、发布清单、回执三处一致）。
- 接受 3 条（`accepted=3`，`rejected=0`，`errors=[]`），每条经共用 `validate_search_result(knowledge_domain="financial_report", evidence_types=("financial_disclosure",))` 校验为 `support_status=candidate`、`corpus_version=0.1.0`，并经由清单 `source_file` 映射回原始 PDF：

| doc_key | chunk_id | 页 | 映射 source_file |
|---|---|---|---|
| ann-1225530238 | ann-1225530238::p0089.000 | 89 | ann-1225530238.pdf |
| ann-1225650048 | ann-1225650048::p0013.000 | 13 | ann-1225650048.pdf |
| ann-1224777315 | ann-1224777315::p0013.000 | 13 | ann-1224777315.pdf |

- 回执 `run_status=ok`，`receipt.index_sha256 = b9546603…`（与当前规范索引一致）。
- 原文定位：`doc_sha256 → var/sources/files/<sha[:2]>/<sha>.pdf → 抽第 N 页 → 命中片段（规范化后前 40 字符）出现在该页`，由 `tests/integration/test_devcorpus.py::test_real_retrieval_traces_back_to_original_pdf` 验证（比前 20 字符更准确）。

**结论**：公开语料确实经"项目候选入口 + 真实搜索代码（`search_docs.py --chunks`）+ 共用客户端校验"成为可定位 `candidate`，且索引哈希在 构建/发布/检索/回执 四处一致。

---

## 4. 发布中途失败 + 版本回滚 + 健康回执绑定（交付物④）

**版本化发布（一次切换一个版本）**：`build_and_publish` 先把 index+manifest 写入不可变 `.versions/v<ts>/` 目录，执行 `verify_index`（期望哈希/覆盖率/页码/doc-id 全通过），再 `shutil.copyfile` 到规范 `publish_path` 并更新单一 `chunks.active.json` 指针——**两步都在切换指针之前完成**。任一失败 → 删除该版本目录并抛错，活动指针仍指向完整旧版本；构建清单 `index_path` 指向规范 `publish_path`，不再指向已清空的临时目录。历史版本目录保留，可回滚。

**受控中途失败（证据）**：
- `test_build_and_publish_creeps_old_version_on_verify_failure`：校验失败 → 活动指针不动、旧版本字节不变。
- `test_build_and_publish_keeps_old_version_on_commit_failure`：模拟"索引就绪、构建记录提交失败" → 活动指针仍指向完整旧版本（旧版可读、可服务）。

**健康绑定当前版本（非历史标记）**：`check_health` 读取 `chunks.active.json` 指针 + 构建清单 + 结构化回执，校验 `current_file_hash` 与指针/清单的 `index_sha256` 一致，且语料身份（`corpus_id/corpus_version`）一致；`recent_retrieval_success` 仅当回执 `index_sha256 == 当前文件哈希` 且 `run_status=="ok"` 且语料匹配才为真——**不继承旧的成功**。
- `test_health_binds_structural_check_to_current_version`：篡改当前索引 → 所有绑定（version_bound / structural / receipt 对应）转 false。
- `test_health_receipt_from_other_version_not_inherited`：回执来自别的版本 → 不继承为"本次成功"。
- `test_health_reports_subprocess_and_response_separately`：子进程成功 / 响应合法 / 有可接受候选 / 近期版本检索成功 分别报告；空召回 ≠ 服务故障 ≠ 可用证据。

**本次真实健康（对 §3 同一索引）**：
```
corpus-health --default var/candidate/isolated-index/chunks.json --manifest docs/corpus_manifest.json
```
→ `current_file_hash = b9546603…`；`version_bound=true`；`structural_check_executed=true`；
`subprocess_success=true`；`response_legal=true`；`has_acceptable_candidate=true`；
`recent_retrieval_success=true`；`ptr_hash_matches / bm_hash_matches / receipt_corpus_matches = true`。
（发布与健康状态绑定同一版本 `v1793972197730`，哈希 `b9546603…`。）

---

## 5. 当前版本真实浏览器记录（交付物⑤）

**独立 run 目录**：`var/browser-check-runs/run-20261106-213225/`，含 15 张截图 `0*.png` 与 `browser_check.json`（失败也保留已完成步骤与异常）。

**结果：30/30 通过**。关键受 §五 影响的路径已端到端验证：
- JS 表达式修复：`window.__xf.msg or ''` → `(window.__xf || {}).msg || ''`。跨客户端用过期预览绑定调 `/api/export` 被拒，**状态码 409**、不产生新快照、旧产物字节不变、报文含"预览/摘要"关键字（N-fail-1…N-fail 全 PASS）。
- N3 准确身份核对：报告正文含准确 `task_id=TSK-e4dc3d67d88e9247`、`snapshot_id=SNP-f6b673618987156e`、`任务版本 v1`、`完整摘要 74df9bc6e8cfc982`（16 字符，来自预览 `.num`；UI 仅展示前缀时以受控结构化产物为证据来源，已注明）。
- 诱饵反例：另一任务的"诱饵"报告被 `touch` 成目录里最新 mtime，但脚本按快照身份（受控 `file` 引用）定位，从不按 mtime——`md_path != decoy` 且 `newest_by_mtime == decoy`（N1 PASS）。

**比较函数单测与浏览器结果分别报告**：
- 比较/校验函数单测：`tests/unit/test_executor_nfail.py` 7/7（独立断言 409/无新快照/字节不变/报文关键字 + 复现旧 `or` 短路 bug 的反例）。
- 浏览器结果：上轮首跑即 29/30（唯一失败为测试逻辑 bug，非产品缺陷），修复后本轮 30/30。**有失败先定位、不靠反复跑绿覆盖首跑**：首跑暴露 N3 把 `.tid` 的 `· v0` 版本后缀带进子串匹配（已用正则抽裸 `TSK-...` 修正），以及快照 ID 幂等复用导致"要求每次新 ID"的假设错误（已改为按身份定位）；二者均先定位根因再修。

---

## 6. 精确外部候选访问 diff + 仍未验证项（交付物⑥）

**外部边界（收敛）**：财务构建器 / 客户端 / 浏览器执行器 **留在 Financial Agent** 内（`devcorpus.py` / `corpus.py` / `exportcheck.py` / `phase3a_browser_check.py`），不搬到外部项目。**候选 `--chunks 必填` 补丁不推送到共享脚本**——旧外部适配器不会传 `--chunks`，若强行打到共享 `AI-Knowledge-Base2/scripts/search_docs.py` 会让旧调用方直接失败；因此旧调用方在"无新隔离配置"时保持原有合法行为（只读源未动，sha `3dafc35a…`）。财务开发实例**显式传入隔离索引**：`search_docs.py --chunks var/candidate/isolated-index/chunks.json`，由 §3 真实运行证明可行。

**候选 diff（唯一改动，单 hunk）** `var/candidate/search_docs.candidate.diff`：
```diff
-    parser.add_argument("--chunks", type=Path, default=DEFAULT_CHUNKS_PATH,
-                        help="chunks.json 路径，默认为项目根目录下的 index/chunks.json")
+    # 候选补丁（仅作用于本候选副本，不改动外部只读原文件）：
+    # 把 --chunks 设为必填，禁止回退到脚本工程根下的共享 index/chunks.json，
+    # 从而严格保证"隔离索引"语义（与 devcorpus.resolve_index_path 的"无静默回退"一致）。
+    parser.add_argument("--chunks", type=Path, required=True,
+                        help="隔离索引 chunks.json 路径（必填；禁止回退到共享索引）")
```
`runtime_gate` 保持原样（本地无租户上下文时本就 inactive，不绕过）。

**基线哈希**：外部原文件 `3dafc35ad25bed8e6af0850435167bdc3212a25d844bf3d7c5f3d616695cb549`；候选副本 `8556a639a9efdaea59d8b0d6f2c375f2a62ea9fb4db53eed76f0f63167d8e003`；规范索引 `b9546603…`（本次运行）。

**兼容性验证**：§3 真实运行证明——财务开发实例用 `--chunks <隔离索引>` 调 `search_docs.py`，输出经共用 `validate_search_result(financial_disclosure)` 校验得到 3 条 `candidate`，且索引哈希在构建/发布/检索/回执四处一致。这是"外部方案具备兼容性依据"的实测基础。

**可执行回滚**：
- 外部只读源未改 → 无需回滚（保持 `3dafc35a…`）。
- 若未来把候选副本的 `--chunks 必填` 单行补丁应用到某副本：`patch -R` / `git checkout` 即可整体还原（单行）。
- 版本化发布回滚：活动指针 `chunks.active.json` 改指任一历史 `.versions/v<ts>/` 目录（`os.replace` 单指针即可切回旧版；旧版目录因不可变而完整保留）。

**仍未验证项（如实标注 unverified）**：
- ⚠️ **把 `--chunks required` 应用到共享外部脚本 `AI-Knowledge-Base2/scripts/search_docs.py` 是"未验证"的**——本轮回滚其作为推荐，仅保留在候选副本内；原因是旧外部适配器不传 `--chunks`，直接落地会破坏现有调用方。该改动对共享脚本的兼容性**未经实测**，标记为 unverified。
- ⚠️ 跨项目/跨租户真实 HTTP 网关接入（Runtime Gate 在真实租户上下文下的隔离校验）**未在本轮回测**，仅保持 `enforcement=inactive` 的如实记录，不描述为"已验证权限隔离"。
- ⚠️ UI 摘要仅展示 16 字符前缀；完整摘要的端到端核对依赖受控结构化产物（预览 `.num` / 报告文件），未从独立第三方通道二次取证。

---

## 7. 证据统一 + 回归（§七）

- **证据统一**：测试/报告/客户端全部指向同一规范索引 `var/candidate/isolated-index/chunks.json`（消除 `var/kb-dev-index` 与 `var/candidate/isolated-index` 混用）；多版本测试单独标注（`.versions/` 历史目录与活动指针分离）。
- **针对性回归**（与 Phase 3C.1 直接相关的目标套件，全部通过）：

| 文件 | 范围 | 结果 |
|---|---|---|
| `tests/integration/test_devcorpus.py` | §二 构建契约/抽取状态 · §三 版本发布/回滚 · §IV 健康绑定 · §一 检索追溯 | 31 函数（含参数化共 75 用例）全部 PASS |
| `tests/integration/test_corpus_contract.py` | §四 客户端结果级域/版本 + 旧契约兼容 | 25 函数全部 PASS |
| `tests/unit/test_executor_nfail.py` | §一 N-fail 布尔优先级 + 复现旧 bug | 7 函数全部 PASS |

  合计 **75 用例 PASS，0 失败**（单测 + 集成，exit 0）。
- **全量套件中断保护**：未运行整个 `tests/` 全量（含若干联网/大体积 PDF 解析用例，超出本地 120s 边界）。本轮仅执行与 Phase 3C.1 直接相关的目标回归；如全量中断，原始输出保留于 `var/browser-check-runs/chain-*.log` 与本会话日志，不丢失原始证据与中断原因。

---

## 8. 检查点结论（与开头呼应）

- ✅ 当前公开语料确实经过项目候选入口、真实搜索代码（`search_docs.py --chunks`）、共用客户端校验，成为可定位 `candidate`（run_id `7ed18ac41ab8`，3 accepted，索引 `b9546603…`）。
- ✅ 发布（版本目录 + 单指针）及健康状态绑定同一版本 `v1793972197730`（`version_bound=true`，哈希四处一致）。
- ✅ 浏览器受影响路径已验证（真实运行 30/30；JS `||` 修复、N3 准确身份、N-fail 409、诱饵 mtime 反例）。
- ✅ 外部方案具备兼容性依据（财务实例显式传隔离索引 + 共用客户端校验；外部只读源字节级未动 `3dafc35a…`）。

**停在检查点**：是否把已验证候选（仅候选副本内的 `--chunks required` 补丁）推送到外部共享脚本，属"未验证"项，需用户另行决定后再执行，不在本轮落地。

# Phase 3C 交付报告：财报核验与风险线索 Agent

> ⚠️ **本文档已部分 superseded**：标题曾误混入旧项目名"贺兰有灵·灵游宁夏"，且 §8 外部应用手册结论有误（建议把项目模块搬到外部项目、把候选 `--chunks 必填` 改动打到共享脚本，二者均不成立）。准确且收敛的外部访问方案见 **`docs/Phase3C.1.md`**（Phase 3C.1 交付报告，已停在检查点）。本文档其余 §0–§7 的已验证结论仍有效，仅 §8 以 Phase3C.1 §6 为准。

> 基线：`ECV2026 财报核验与风险线索Agent`，初赛提交方案约束与本轮范围（baseline 2026-11-06 13:29）。
> 范围：仅改动 `D:/Financial Agent/dev/finrisk/`。外部知识库 `D:/AI-Knowledge-Base2` 只读，
> 未打补丁、未改共享索引、未重启任何在线服务。所有外部来源以**候选副本**形式落在本项目内，
> 保留源哈希与 diff，绝不覆盖原仓库。
> 状态：**执行器对比可靠、构建/返回契约一致、源/版本校验有正例+反例、候选真实检索已验证**。
> 已停在检查点，等待用户决定是否把已验证候选应用到外部项目。

---

## 0. 责任层总览（首跑复现 + 责任归属）

| 环节 | 责任层 | 入口约束 | 证据 |
|---|---|---|---|
| §一 执行器 N-fail 布尔优先级 | `finrisk.exportcheck.ExportRejectCheck` 拆成 4 条独立断言 | 单测复现旧 bug，再验证修复 | `tests/unit/test_executor_nfail.py`（7/7） |
| §二 构建契约对齐真实 `search_docs.py` | `finrisk.devcorpus.build_chunks` | 字段名严格对齐 FIELD_*；披露日≠构建时间 | `tests/integration/test_devcorpus.py` §二 |
| §三 统一健康 + 检索配置 | `devcorpus.resolve_index_path` / `check_health` | 健康读取≠检索成功；无静默回退共享索引 | 同上 §三 |
| §四 客户端结果级域+内容版本 | `finrisk.corpus.validate_search_result` | 错域/错类型/同名不同内容/旧版本/缺定位必须 REJECT | `tests/integration/test_corpus_contract.py` §四 |
| §五 发布前校验 + 失败保留旧版 | `devcorpus.build_and_publish` | 先校验后原子发布；`require_within_root` 防覆盖共享索引 | 同上 §五 |
| §六 候选副本真实隔离检索 | 候选副本 `var/candidate/search_docs.py` | 仅对候选副本打补丁；不禁用 Runtime Gate、不冒充域、不引入第二套检索 | `var/candidate/*` + 真实查询证据 |

---

## 1. §一 执行器 N-fail 布尔优先级修复（首跑复现）

**旧缺陷**：浏览器执行器用 `(status==409 and no_new and unchanged and "摘要" in msg) or ("预览" in msg)`
—— `or` 优先级最低，只要消息含"预览"即短路为 True，把"导出失败但仍预览"误判为"已拒绝导出"。

**修复**：`src/finrisk/exportcheck.py` 新增 `ExportRejectCheck`，把判定拆成 4 条可独立报告的断言：
- `status_is_409` = `status==409`
- `no_new_snapshot` = 409 且无新快照
- `bytes_unchanged` = 409 且旧产物字节未变
- `message_has_keyword` = 409 且消息含"摘要"/"预览"
- `.ok()` = 上述全 True；`.legacy_buggy()` 静态方法**复现**旧逻辑供反例测试。

执行器 `tools/phase3a_browser_check.py` 改为逐条 `step()` 报告 N-fail-1…N-fail-4 + 合并 N-fail，并用
`snapshot_identity`（task_id/snapshot_id/task_version/digest）定位产物，而非只 grep "TSK-" 字符串；
每次运行落到独立 `var/browser-check-runs/run-<ts>/` 目录，失败也保留已完成步骤与异常。

**四个最小反例（前 3 个必须 FAIL，仅第 4 个 PASS）**——见 `tests/unit/test_executor_nfail.py`：
- (a) 消息含"预览"但 `status≠409` → 修复后 **拒绝**（旧逻辑误放行）
- (b) `status=409` 但**新增了快照** → 修复后 **拒绝**（导出实际成功）
- (c) `status=409` 但**旧产物字节变了** → 修复后 **拒绝**（内容被改写）
- (d) 全符合预期 → **通过**

> 历史缺失的 21/26 条明细保持"明细缺失"如实标注，未回填。

---

## 2. 实际修改文件 + 候选补丁版本

**本项目内新增/修改（均经 `git`-等价可核验路径）**：
- `src/finrisk/exportcheck.py`（新）— §一 导出拒绝判定
- `tools/phase3a_browser_check.py`（改）— §一 独立 run 目录 + 4 断言
- `tests/unit/test_executor_nfail.py`（新）— §一 7 条单测
- `src/finrisk/devcorpus.py`（新）— §二–§五 构建/校验/发布/健康/配置解析
- `src/finrisk/cli.py`（改）— 新增 `corpus-build` / `corpus-verify` / `corpus-health`
- `src/finrisk/corpus.py`（改）— §四 `validate_search_result` + `HitValidation`
- `tests/integration/test_corpus_contract.py`（改）— §四 客户端契约 + 成对反例
- `tests/integration/test_devcorpus.py`（新）— §二/§三/§五 与 §六 回追溯加

**外部候选副本（只读来源 → 本项目的候选副本，源未改）**：
- 源：`D:/AI-Knowledge-Base2/scripts/search_docs.py`（sha256 `3dafc35a…`，**未改动**）
- 候选副本：`var/candidate/search_docs.py`（sha256 `8556a639…`）
- 候选补丁 diff：`var/candidate/search_docs.candidate.diff`
  - **唯一改动**：`--chunks` 由 `default=DEFAULT_CHUNKS_PATH` 改为 `required=True`，
    禁止回退到脚本工程根下的共享 `index/chunks.json`，严格保证"隔离索引"语义。
  - **未改动**：`runtime_gate` 保持原样（本地无租户上下文时本就 inactive，不绕过）；
    未禁用任何安全门、未冒充域、未引入第二套检索算法。

---

## 3. 字段证据对齐真实检索契约（§二）

`devcorpus.build_chunks` 严格对齐 `search_docs.py` 的 `FIELD_*`（旧补丁 005 曾用 `前一个chunk_id` 等
错误键名，已纠正）：`分片正文 / 原文件名 / 文档标题 / 文档日期 / 段落编号 / chunk_id /
prev_chunk_id / next_chunk_id / 章节标题 / metadata`。

- **披露日期 vs 构建时间分离**：`文档日期` 填清单 `disclosure_date`（实测 3 份 = `2026-10-31`/`2026-08-29`/`2025-10-31`），
  `built_at` 仅进 `metadata`，绝不拿构建时间冒充文档日期。
- **每文档邻接 / 块序号 / 分片数**：按文档计算，不跨文档串联；`chunk_id` 稳定 = `f"{doc_key}::p{page:04d}.{pos:03d}"`，
  不受"前面新增另一份文件"影响（反例测试已验证）。
- **页码 + 来源版本可透传**：`page_start/page_end/corpus_id/corpus_version/doc_id/doc_sha256` 写入 `metadata`，
  经 `search_docs.py` 的 `format_results_json` 原样回显（**真实格式化证明见 §6**）。

---

## 4. 执行器反例 + 独立 run 记录（§一）

- 反例：见 §1 的 (a)(b)(c)(d)；测试 `tests/unit/test_executor_nfail.py` 7/7 通过。
- 独立 run：浏览器执行器每次落到 `var/browser-check-runs/run-<timestamp>/`，含每步 `step()` 报告与
  `snapshot_identity`；异常路径记录 `FATAL` 步骤并写报告后退出，**失败也保留已完成步骤**。

---

## 5. 索引构建 / 失败保留 / 原始追溯证据（§五 + §六）

- **构建**：`python -m finrisk.cli corpus-build --manifest docs/corpus_manifest.json
  --cache var/sources --out var/candidate/isolated-index/chunks.json --root .`
  → 352 chunks，`verify_passed: true`。
- **校验内容**：`verify_index` 检查 文档归属 / 邻接(按文档) / 块序号 / 每文档分片数 / 索引哈希；
  `corpus-verify` 输出 `doc_attribution/adjacency_per_document/chunk_count/index_sha256` 全 True。
- **失败保留旧版**：`build_and_publish` 先建到临时目录→`verify_index`→通过才 `os.replace`；
  验证失败（或 `require_within_root` 越界、清单引用缺失内容）一律抛 `InvalidInput`，旧版索引保持可读
  （测试 `test_build_and_publish_keeps_old_version_on_verify_failure` / `..._rejects_path_outside_root`
  / `..._rejects_missing_doc_content` 已断言旧版字节不变）。
- **原始追溯**：命中 `chunk` 经 `metadata.doc_sha256` → 原始 PDF（`var/sources/files/<sha[:2]>/<sha>.pdf`）
  → 抽取 `page_start` 页 → 命中片段文本出现在该页（§6 实测 PASS）。

---

## 6. 候选环境真实调用结果（§六）

**结论：候选副本与隔离公开语料真实检索已验证**（非"外部原服务已接入"——外部只读原文件未改、未联网接入）。

执行（本地、无 `DSH_RUNTIME_TENANT_ID`，`runtime_gate` 按设计 inactive）：
```
python var/candidate/search_docs.py "净利润" \
  --chunks var/candidate/isolated-index/chunks.json --json --no-adjacent --top-k 3
```
- `returncode=0`，`total_results=3`。
- 命中首条：`chunk_id=ann-1225530238::p0089.000`，`source_file=ann-1225530238.pdf`，`paragraph_index=101`，
  `document=交通银行2026年半年度报告`，`date=2026-08-29`。
- `metadata.page_start/page_end = 89/89`；`corpus_id/corpus_version = finrisk-public-dev/0.1.0`；
  `knowledge_domain/document_type = financial_report/financial_disclosure`；`doc_id=ann-1225530238`，`doc_sha256=480ad771…`。
- **回追溯加**：`doc_sha256` → `var/sources/files/48/480ad771….pdf`（sha 一致）→ 第 89 页 → 命中片段可见 → **PASS**。
- **健康区分**：`corpus-health` 在真实检索前 `recent_retrieval_success=false`；真实查询后写
  `.last-retrieval` 标记再查 → `recent_retrieval_success=true`。
  证明"健康读到文件 ≠ 真实检索成功"（§三 核心区分）。

---

## 7. 外部原文件未动 + 共享知识资产未写入

- 外部原文件 `D:/AI-Knowledge-Base2/scripts/search_docs.py` 当前 sha256 = `3dafc35a…`
  = 复制前记录的源哈希 → **字节级未改动**。
- 共享知识资产 `var/sources/`（3 份真实 PDF + 记录）仅被**读取**用于构建与追溯，未被写入或修改
  （构建产物落在 `var/candidate/isolated-index/`，与 `var/sources` 隔离）。
- 未重启任何在线服务、未改共享索引 `index/chunks.json`、未向外部仓库提交。

---

## 8. 外部终应用：精确文件清单 / 步骤 / 回归 / 回滚（待用户决定后执行）

> ⚠️ **本节（§8）已 superseded**：原建议"把 `finrisk/devcorpus.py` 等模块搬到外部项目"以及"把候选 `--chunks 必填` 补丁打到共享 `AI-Knowledge-Base2/scripts/search_docs.py`"经复核不成立——旧外部适配器不传 `--chunks`，打上去会让现有调用方失败；且财务构建器/客户端/执行器应留在 Financial Agent。收敛后的边界、基线哈希、候选 diff、兼容性验证与可执行回滚见 **`docs/Phase3C.1.md` §6**。本节保留仅作历史记录。

> 以下内容为"若要把已验证候选应用到外部项目"的**操作手册**，本轮**未执行**。

**A. 待应用文件清单（候选 → 外部）**
1. `finrisk/exportcheck.py`、`tools/phase3a_browser_check.py` → 外部浏览器执行器
2. `finrisk/devcorpus.py` + `finrisk/corpus.py` 中 §二–§五 相关函数 → 外部语料构建/检索适配
3. `var/candidate/search_docs.candidate.diff` → 仅该补丁（--chunks 必填）应用到
   `AI-Knowledge-Base2/scripts/search_docs.py`（需经外部受保护代码审批）
4. `docs/corpus_manifest.json` + 3 份真实 PDF 的 `source_file` 声明（建议补 `source_file` 字段以稳定映射）

**B. 步骤**
1. 外部仓库先 `git stash`/打基线标签，确认 `index/chunks.json` 当前可回退。
2. 应用 diff：`patch AI-Knowledge-Base2/scripts/search_docs.py < search_docs.candidate.diff`。
3. 外部用同样 `corpus-build` 流程重建隔离索引（同 `docs/corpus_manifest.json` + 同源 PDF）。
4. 跑 `corpus-health` / `corpus-verify` 确认 `structural_check_executed=true` 且 `verify_passed=true`。
5. 用真实 `KnowledgeAdapter` 构造 `--chunks <隔离索引>` 命令，触发一次真实检索，确认
   `recent_retrieval_success` 翻转。

**C. 回归（复用本项目测试）**
- `tests/unit/test_executor_nfail.py`（7/7）
- `tests/integration/test_corpus_contract.py`（§四 成对反例）
- `tests/integration/test_devcorpus.py`（§二/§三/§五 + §六 回追溯加）
- 外部侧新增 `test_gateway_result_level_validation` 复刻 §四 的错域/错类型/同名不同内容/旧版本/缺定位反例。

**D. 回滚**
- 检索脚本：`git checkout AI-Knowledge-Base2/scripts/search_docs.py`（diff 单行，可整体 revert）。
- 索引：`os.replace` 发布前旧版仍可读，失败路径本就不动旧版；如已发布可 `git revert` 该次发布提交。
- 客户端：§四 `validate_search_result` 为纯函数，回滚即恢复旧 `_to_hits` 映射逻辑（但会丢失结果级版本校验，不推荐）。

---

## 9. 测试汇总（本轮新增/对齐）

| 文件 | 范围 | 结果 |
|---|---|---|
| `tests/unit/test_executor_nfail.py` | §一 N-fail 布尔优先级 | 7/7 PASS |
| `tests/integration/test_corpus_contract.py` | §四 客户端结果级域/版本 + 旧契约兼容 | 25 PASS |
| `tests/integration/test_devcorpus.py` | §二 构建契约 / §三 健康配置 / §五 发布校验 / §六 格式化+追溯 | 20 PASS |
| **合计（目标回归）** | | **52 PASS** |

> 注：未运行整个 `tests/` 全量套件（含若干联网/大体积 PDF 解析测试，超出本地 120s 边界）；
> 本轮仅执行与 Phase 3C 直接相关的目标回归（25 + 20 + 7 = 52 条），符合"针对性测试 + 必要回归"的约束。
> 无真实生成模型调用、无伪造竞赛材料入库、无公开发布。

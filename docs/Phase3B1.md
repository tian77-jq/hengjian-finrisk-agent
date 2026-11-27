# Phase 3B.1：缓存可信性、检索契约、浏览器取证 + 外部接入变更包

时间：2026-11-06。版本：`0.4.1-phase3b1`。schema 不变（仍为 v4）。

本轮按任务书执行：先复现四个静态发现（区分产品缺口/测试缺口/文档过度表述），
再修责任层，再定向回归与适当回归。**外部知识库全程只读**；外部接入以
候选变更包形式交付（`external_changes/`，未应用、未验证）。

复现证据：`docs/phase3b1_gap_probe_before.txt`（修复前，四缺口全部实锤）
→ `docs/phase3b1_gap_probe_after.txt`（修复后，11/11 检查通过，探针 exit 0）。

## 1. 缓存可信性落实到实际字节（产品缺口，已修）

**复现（修复前）**：文件被同长度篡改后——
- `fetch()` 回读返回 `cached=True, verify_status='verified_pdf'`（只查记录+文件存在）；
- `load_manifest()` 通过（只比对"清单 sha"与"记录 sha"两份元数据）；
- `register_cached_source` 依据 `record.verified` 照常登记。
三个入口都在比较元数据，没有一个看**实际字节**。

**修复（`sources.py`）**：
- 新增 `FileVerification`（`intact / missing / size_mismatch / hash_mismatch`）
  与 `SourceCache.verify_file()`：存在、实际大小、实际 SHA-256 三核对；
  `resolved_record(url, sha256=None)`：按**内容版本**在历史里解析记录
  （URL 出现新版本后，旧清单仍定位到保留的旧字节），并核对实际字节；
- 三个入口共用这一条路径：`fetch()` 回读前先 verify（坏缓存不当有效，
  受控重取并在 notes 留痕"重取不是无痕修复"，被篡改文件被本次下载恢复）；
  `corpus.load_manifest()` 先按清单 sha 解析内容版本再 verify 实际字节
  （元数据一致但文件被换 → 拒绝）；`actions.register_cached_source()` 同理拒绝；
- **分层核验报告**：登记结果返回 `verification = {byte_integrity,
  content_check, metadata, parse, business}`——`verified_pdf` 只覆盖"下载当时
  通过 PDF 三道检查"，发布主体/公告 ID/期间等是调用方声明、未经独立核实
  （`notes` 固定注明），各层不得合成一个 "verified"；
- 附带加固：`os.replace` 在 Windows 上偶发被 AV/索引器占用（WinError 5），
  原子写按递增间隔重试 4 次后再失败。

**回归**：`test_sources_cache.py` 新增 6 条（16/16 全过）：分层状态逐一验证、
同长替换后回读拒绝+留痕、删除后回读拒绝、旧版本清单解析、新旧清单各自解析、
清单拒绝篡改字节、登记拒绝异常缓存+分层报告。
**定位修正**：探针与测试中"同长替换"标记原为 17 字节（含连字符）导致实际
触发 size 分支——已改为 16 字节，1b 现正确报 `hash_mismatch`。

## 2. 客户端对齐真实知识服务契约（产品缺口，已修）

**复现（修复前）**：用真实 `SearchResult` 字段形状（`source_file / chunk_id /
section_title / metadata`，见 `models.py`）喂给客户端——`_to_hits` 读的是
`source.file / id / source.page`，`doc_key` 取空直接抛 `InvalidInput`，
整次检索无法转换，且失败无类别诊断。之前的模拟测试喂的是自造形状，
"通过"不能证明兼容真实服务。

**修复（`corpus.py`）**：
- 契约冻结 `CONTRACT_VERSION = "kb-knowledge-api-search-v1"`（按 models.py
  只读核对）；`_to_hits` 按真实字段解析；
- **显式映射**：清单文档新增 `source_file` 声明（入库后外部索引中的
  "原文件名"）；只有显式声明且归一化匹配的结果才映射回 `doc_key`——
  未声明/未知文档进 `SearchOutcome.rejected`（逐条诊断：
  `unknown_document / no_corpus_selected / missing_location / missing_score /
  invalid_result`），**绝不把本地清单版本贴到未验证归属的结果上**；
- **checks 只记实际执行且通过的检查**："source_file 映射 → ann-xxx"、
  "服务端声明域过滤生效"（仅当 `domain_filter.requested==returned` 时才写）；
  语料范围未发给服务端、契约无内容哈希无法证明片段属于清单绑定版本——
  都如实进 `pending`，不写"服务端已过滤/来源已核实"；
- **片段全文保存**（`snippet` 不截断）；短预览由 `preview(limit)` 单独生成、
  标明截断与"否定/单位/期间/例外可能在被截部分，回查用完整 snippet"；
- 失败分类：`invalid_json / invalid_contract / response_too_large(10MB) /
  http_error / network`，绝不变成成功空结果；
- `hits_are_read_only()` 空函数**已删除**（见 §3）。

**回归**：`test_corpus_contract.py` 重写（18/18）：真实形状正例（映射/全文/
checks/pending）、未知文档、无清单、缺 chunk_id、缺 score、坏 JSON、
错结构、过大响应、422、不可达、重复 source_file 声明拒绝、预览截断记录。
模拟服务明确标注为模拟；未发生真实外部调用，不写成接入通过。

## 3. "检索只读"靠状态前后证据（测试缺口 + 文档过度表述，已修）

`hits_are_read_only()` 空函数对"调用链没有副作用"零证明力——已删除，
Phase3B.md 对应表述已纠正。新测试
`test_search_entry_leaves_business_state_unchanged` 通过**真实检索入口**
（`KnowledgeGatewayClient.search` × 本地模拟服务）覆盖四种形态
（正常召回/空召回/空结果/服务端拒绝），逐表对照业务状态：
`task/document/fact/fact_revision/calculation/calc_input/claim/claim_ref/
review/report_snapshot/fact_candidate/assumption`——计数与事实修订内容摘要
全部不变；允许的查询审计单独列明（`record_search_query` 只写
`search_query_recorded` 审计事件，`executed=False`），测试断言审计表
恰好增加对应条数且不混入其他事件。

## 4. 浏览器取证绑定本次操作（执行器缺口，已修）

**复现（修复前）**：N 段按目录 mtime 取最新 `*.md` 再查关键词——取证对象
与本次按钮操作/当前快照无身份关联。

**修复（`tools/phase3a_browser_check.py`，执行器；产品代码未动）**：
- 导出取证改为：导出前记录页面产物表快照集合 → 点击导出 → 等**本次操作
  产生的新快照**出现在页面受控产物表（对象绑定）→ 按该行"文件"受控引用
  读取文件 → 核对报告中快照 ID / 任务 / 版本 / 摘要 / 复核来源 / 原文引用；
- **干扰反例**：预放另一任务的诱饵报告并将其 touch 成目录最新 mtime——
  取证仍按身份定位（诱饵被忽略）；
- **失败反例**：过期预览绑定的导出请求被 409 拒绝、快照集合不变、
  旧产物字节不变（不误判成功）。产品行为佐证：任何写入后旧预览盒被清空，
  页面上不存在"拿失效预览点击导出"的按钮（这正是 3B 边界一修复的行为）；
- D 段等待绑定对象：目标事实行用词边界精确匹配 `net_profit_parent`
  （修复了此前子串匹配命中 `net_profit_parent_deducted` 的取行错误），
  断言该行显示改后值 90000 且详情含 r2/raw_mismatch；
- 证据链：新一轮结果写入前，上一轮保留为 `browser_check.previous.json`，
  不把修正后的通过覆盖历史。

**结果**：26/26（连续 8 轮通过；稳定化过程中曾有 1 轮 21/26，其失败项
未被 JSON 链保留——链深一层，如实记录）。3B 浏览器 6/6 照旧。

## 5. 外部 RAG 接入候选变更包（`external_changes/`，未应用）

调用链审计修正了上一轮"索引路径固定"的过度表述：
- `search_docs.py` **原生支持 `--chunks`**（且路径过 `runtime_gate`）——
  隔离索引入口已存在，缺的只是 adapter 不传；
- `INDEX_FILE` **只影响 /health**（且仅 root=="/data" 分支），不影响真实检索；
  子进程 env 白名单（PATH/SYSTEMROOT/PYTHONDONTWRITEBYTECODE/PYTHONUTF8）
  之外的环境变量都到不了检索子进程；
- "没有 HTTP 入库端点"不等于需要新增 HTTP 上传——正确路径是
  **离线建索引 + `--chunks` 隔离读取**，检索服务保持只读。

交付物（`external_changes/README.md` + `patches/`）：
- 001：`models.py` 枚举扩 `financial_report` / `financial_disclosure`
  （目标 sha256 `640abe79…` 记录在补丁头）；
- 002：`main.py` `_matches_domain` 金融域硬元数据分支（fail-closed）+
  `/health` 增报**检索子进程实际索引路径与 sha256**（健康-检索同数据对账）；
- 003：`evidence_types.yaml` 金融域词表（仅 `financial_disclosure`）；
- 004：`knowledge_adapter.py` `KB_SEARCH_CHUNKS → --chunks` 传递 +
  `effective_index_path()`（未设 env 时行为逐字节不变）；
- 005：新文件 `scripts/build_finrisk_dev_index.py`——离线从 finrisk 清单+缓存
  建隔离索引（绑定内容版本+实际字节校验→按页切块→metadata 显式声明金融域→
  原子写+写后自校验+旁车 sha256），不动任何共享知识数据。

四个 diff 补丁均通过 `git apply --check`（**仅校验，未应用**）；生成前后
外部目标文件 sha256 逐一比对一致（生成器 `tools/phase3b1_build_external_pkg.py`
幂等、对外部只读）。隔离/回滚/回归方案见 `external_changes/README.md` §3–§5。

## 6. 测试与验证汇总

| 层 | 结果 |
|---|---|
| 定向回归 | 来源缓存 16 + 语料契约 18 = 34 passed |
| 全量 pytest | 见 §8（本轮新增/重写 24 条） |
| 3A 浏览器 | 26/26（新取证逻辑；连续 8 轮通过） |
| 3B 浏览器 | 6/6 |
| 3B.1 探针 | 修复后 11/11，exit 0（after.txt） |
| 补丁可应用性 | 4/4 `git apply --check` OK（未应用） |
| 外部只读验证 | 生成前后外部文件 sha256 全部一致 |

## 7. 分项报告（任务书 §六）

1. **内部修复状态**：四项全部修复并回归（§1–§4）；
2. **测试执行完整性**：定向 34 + 全量 + 浏览器 26+6 + 探针 11；模拟测试
   均标注模拟，未把模拟写成真实接入；
3. **执行器改动影响**：3A 脚本取证逻辑重写，产品代码未动；D 段取行错误
   （子串命中 deducted 行）属执行器 bug，本轮修复；
4. **外部接入准备程度**：变更包完成（补丁+隔离+回滚+回归+健康对账方案），
   **未应用、未运行、未验证**；
5. 真实语料入库=否、真实检索=否、模型生成=否、真实人工验收=否、
   赛事资料=否——逐项据实保留。

## 8. 停止点

按任务书停在"内部修复完成 + 外部具体变更包"检查点：不应用外部补丁、
不改共享知识数据、不启动或替换外部正式服务。下一步等审批
`external_changes/`（决策点见其 README §7）。

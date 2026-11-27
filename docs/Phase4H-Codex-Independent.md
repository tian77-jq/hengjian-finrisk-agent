# Phase4H：Codex 独立复验与遗漏补修（2026-11-08）

交接来源：`WB2CODEX-20261108T0930-01a1aedc`。本轮为独立审查和完成交接中未修实的部分，不代表完整产品验收，不启动下一阶段功能。

## 1. 版本与证据类别

起点为 `11530a02fbd5ab78badcc9b2543eaf2ae82fdd3c`，分支 `work/phase4e-protocol-readiness`，远端 0。起点工作区、HEAD 归档树和 manifest 的源码哈希均为 `b06898d4162d35908dc1497c39f3cb583651d4f894462ee3caf6f86b60172a95`，`probe()==manifest`。用户自有 `AGENTS.md` / `DEVELOPMENT_ACCEPTANCE_RULES.md` 未提交修改保留。

修后已测源码为 `4a22a9fd3feea8392395ccfd0628ac386fe38e64ab0d4ac35892635eef46c0b5`。本报告在全量结束后增加；它不进入 source_hash，docs_hash 在文档收尾后重新生成并做构建检查。Git 提交身份取提交后本地账本，不在同次提交内制造自指 SHA。

本轮证据根：`.git-local/codex-handoff-20261108T094609/`（仓库根相对路径，被 Git 忽略，不自动进入提交包）。完整命令、cwd、解释器、运行前后源码身份、退出码见各 `run.json`；原始 stdout 和 JUnit 同目录。脚本运行日志不冒充真实模型质量或人工验收。

## 2. 交接 A–G 逐项核查

- **A：三项责任层修复。本人独立验证列明路径。** 精确单项 READ 只回指定事实，未知/越界引用、旧清单/修订、选中排除冲突不默认 all；相同输入复用、SYSTEM 文本改变不复用；根取消后纠正的迟到内容为 cancelled、items 空，另一根仍可生成。HTTP、CLI、Chrome 本轮各有实际执行。未声称穷尽所有并发时序或真实 Jev 语义。
- **B：原始历史模型记录已核对，本轮没有亲自重新外发。** 读取 calls.jsonl、intent-calls.jsonl、8 份草稿及范围记录。按请求/时间分开，有 8 条带实际返回/上游错误的历史外发记录（DS5/HY42/Jev1），两条 generated 的 structure/numeric passed，semantic_support=unreviewed、human_decision=pending；另有未派发的预算拦截记录，不能算网络外发。历史调用数有记录支持，费用和当时界面操作全过程未独立重放。
- **C：本人独立运行起点全量 852，退出码 0。** 原 WB 的 847/852 JUnit 也单独读取，不能把二者或本轮重跑相加。修后新全量为 856，见下节。
- **D：WB 自述的“独立复验”仍归 WB 执行。** 其 verify-result / followup / F-01 记录是参考证据；本轮另写自己的黑盒脚本，不 import 其测试模块，独立构造隔离库、传输替身与断言，最终 8 组通过。
- **E：普通复用及页面显示已实测；另一路遗漏已亲自补修。** 普通分支的响应、落盘、HTTP 列表/详情、CLI 回读一致；真实 Chrome 显示“历史复用 2 次”，刷新保留，测试替身明确显示“非正式”。但 NONE 声明复用分支遗漏持久化，见下一节。
- **F：起点文档 v0.13、manifest 静态身份有据。** 它们描述旧快照，不能把修后哈希回填成旧版。当前增量以本报告和 README 顶部为准；未反复扩写 D1–D5、未升级 CAP 数量或声称新增业务能力。
- **G：起点 HEAD 树/工作区/manifest 源码一致及无远端已亲自复算。** 新修复的小提交、暂存审查、受保护文件哈希、提交后树身份另留本轮账本。读旧 post-commit 日志不替代当前复算。

## 3. 新复现的遗漏：F-01 仍有第二条未保存的复用路径

`explain.prepare_generate()` 在路由返回 `ModelRole.NONE` 且 reason 为 `idempotent_reuse` 时，原代码只在返回副本追加事件和 `reused=True`，直接返回；没有 `save_draft`。普通复用分支虽已修，但不能据此推断所有路径均保存。

独立脚本修前实际结果：返回 reused=True、外发 0；重新读取草稿 `reuse_count` 为 0→0。有效回归首跑为 2 失败/2 通过，失败集中在声明复用及声明/普通混合路径。另一次首跑中“tuple 与 JSON list”比较失败属于执行器比较方法错误，已改为持久化前后回执比较，原日志保留，不记作产品缺陷。

修复仅增加 `_record_reuse(ws, reusable)` 并让两条路径调用：保存 `idempotent_reuse`、`reuse_count`、`last_reused_at`；存储 `reused=False` 保留原生成事实；响应副本 `reused=True` 表示当前请求复用。既有 items、call、缓存身份、取消、路由、预算和发布资格保持原有语义。新增测试独立构造 StubProvider，永久 test_double。

## 4. 本人实际执行

以下集合分别记录，不相加当“总测试数”。使用项目 `.venv/Scripts/python.exe` 和真实 `pytest`，不是读取旧结果代替执行。

- 起点全量：`852 / 0 failure / 0 error / 0 skip / 345.459s / exit 0`，source_hash 前后均 `b06898d4…`。证据 `baseline-full-20261108T094610363846/`。
- 修前有效回归：4 条中 2 失败、2 通过、exit 1。证据 `reuse-regression-before-normalized-20261108T095302966619/`。
- 修后定向：新增复用回归 + 既有 Phase4H + explain_flow，`62 / 0 / 0 / 0 / 24.647s / exit 0`。证据 `reuse-regression-after-20261108T095324729619/`。
- 修后全量：`856 / 0 / 0 / 0 / 331.339s / exit 0`，source_hash 前后均 `4a22a9fd…`。证据 `final-full-20261108T095415559140/`。
- 独立黑盒：`independent-*/result.json` 保留每轮；最终 8 组通过，覆盖服务、缓存、取消、HTTP/CLI、Chrome 和业务表不变。修前 6 过/1 失败及早期执行器错误不覆盖。
- 浏览器：真实本机 Chrome/CDP 打开回环工作台、点击 N5 列表/详情与局部 READ、读取 DOM、截图、刷新。`reuse-list-detail.png` / `read-local-scope.png` / `browser-dom.json` 位于最终 independent 目录；传输为合成离线替身，页面明确标替身；不是独立人审或真实 Jev 判断。

复现命令（cwd 仓库根；runner 的完整 pytest argv 与 basetemp 见 run.json）：

```powershell
dev/finrisk/.venv/Scripts/python.exe .git-local/run_codex_checks.py baseline-full tests
dev/finrisk/.venv/Scripts/python.exe .git-local/run_codex_checks.py reuse-regression-before-normalized tests/integration/test_reuse_persistence.py
dev/finrisk/.venv/Scripts/python.exe .git-local/run_codex_checks.py reuse-regression-after tests/integration/test_reuse_persistence.py tests/integration/test_phase4h_review_fix.py tests/integration/test_explain_flow.py
dev/finrisk/.venv/Scripts/python.exe .git-local/codex_handoff_check.py
dev/finrisk/.venv/Scripts/python.exe .git-local/run_codex_checks.py final-full tests
```

本轮模型真实外发 0；未读取真实 Key 值/前缀/长度，未新增 human 决定、正式纳入或财务事实。账本/草稿是隔离测试数据。未改外部知识库、无远端/push。

## 5. 原书、初赛承诺与未验证边界

重读指定《Agent开发经.docx》相关原文，SHA-256 为 `da2c7b32844a67f1a0aff5a533d12823c46a36e69187446dd6625269bbbd477f`。贺兰有灵“第二处”误变排除对象对应本轮范围检查；砼智销数量更正与局部 35/35 对应持久化/入口/页面同查；正文、面板、依据页同版本对应本轮回读；“召回≠相关≠支持”要求不将结构/数值通过当语义支持。这些是有来源的错误机制，不是已重放旧事故，也不是当前金融任务的测试答案。

本轮服务 F1/N1 对象选择到 F5/N5 解释草稿、T6 展示一致性，保持 F7 人工门禁。对应复赛 J2 稳定完成任务、J4 可理解交互及 J5 版本追溯；不据测试数量预测比赛得分，不声称增加极智平台能力。

仍未验证：Jev 当前可用真实语义及目标映射（历史 HTTP451）、中文期间扫描口径、0.80 阈值标定、解释语义采信/真实独立人审/正式纳入、UI 在途取消、F-02 并发迁移锁首错根因、平台/赛事资料/提交包。F-02 原就登记未完成，不能因本轮全量通过抹去其历史失败，亦未擅自修预算代码。未核验 WorkBuddy 原项目页面选中状态或替用户开展下一阶段。

本轮质量结论为 **CONDITIONAL_PASS（列明范围）**：遗漏已修并有反例、回归和入口证据；完整 Agent / 自动自然语言 / 语义与人工验收未放行。完成性、正确性、证据、回归、复现、安全、追溯、诚实八项的依据分别为本报告 A–G 映射、修前/后断言、原始日志、852/856 全量、run.json、受保护哈希/隔离数据、Git 树/清单及显式未测清单。

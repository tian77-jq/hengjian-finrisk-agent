# 测试结果（复赛版 v2 · v0.3 事实校准）

> **状态**：内部草稿，非提交就绪。v1 保留不覆盖。**v1 的「75 例通过」已撤销**（见 §1）。
> **修订依据**（用户复核点 3）：「75 例」缺少原始 pytest 记录支撑；不能用 daily log 或阶段总结代替；`26/26` 属后续执行器版本，不能挂在最早 Phase 3A 名下；「377」须保持历史口径、不与后续定向测试相加。
> **核对全过程与原始输出**：`../../05-Iteration/TEST-COUNT-AUDIT.md`；快照登记见 `../../01-RunnableAgent/run-evidence/SNAPSHOT-MANIFEST.md`。

## 1. 测试计数核对结论

| 说法 | 本轮判定 |
|---|---|
| 三个回归文件 `31 + 25 + 7 = 63` 个顶层测试函数 | ✅ 静态计数一致；**真实 collect-only = 63 用例**，三文件内无 parametrize、无 `pytest_generate_tests`、`test_corpus_contract.py` 的唯一 class 是 HTTP handler |
| 「参数化共 75 例」 | ❌ **未独立核实**：无原始 pytest 输出 / JUnit / 逐例记录能解释 +12 的差额。`.pytest_cache/nodeids` 是历史缓存（430 条，含已删除用例），不能当当前证据 |
| 处理 | 材料改为「63 用例（当前 collect）+ 历史 75 未独立核实」；本轮新运行**另开 run**，不补写成旧记录（R18） |

原始记录：`../../01-RunnableAgent/run-evidence/v03-pytest-collect-raw.txt`（命令、Python 3.13.14、pytest 9.2.0、三文件 sha256 指纹、完整 collect 输出）。

## 2. 成绩与版本绑定表（不混称同一阶段，用户复核点 3）

| 数字 | 出处（包内） | 绑定版本与范围 | 说明 |
|---|---|---|---|
| `377 passed` | `../../99-References/engineering/README.md`、`TestPlan.md` §8.4 | **Phase 3B.1 历史口径** | 不与后续定向测试相加 |
| `23/23` | `../../99-References/engineering/docs/Phase3A.md` §5、`Phase3B.md` | **Phase 3A 初版**浏览器执行器 | 最早阶段结果 |
| `26/26` | `../../99-References/engineering/docs/Phase3B1.md` | **Phase 3B.1 新取证逻辑**（连续 8 轮） | 工程 README 第 23 行记作「3A 26/26」属**历史标注不准**，本版纠正；不挂在最早 Phase 3A |
| `30/30` | `../../01-RunnableAgent/run-evidence/browser_check-30of30.json` | **Phase 3C.1** 执行器，run `20261106-213225` | 旧快照保留不覆盖 |
| `32/32` | `../../01-RunnableAgent/run-evidence/browser_check-32of32.json` | **v0.3 修复后**执行器，run `20261106-221147` | 新增 N0b / N3-neg 两步，独立新 run |

> 浏览器记录「已落盘且全部通过」只证明**当时那次运行结果**，不等于本轮或任何后续轮重新完成人工验收。

## 3. 本轮代码修复后的真实测试（B 类，逐例原始输出已保存）

```
命令：.venv/Scripts/python.exe -m pytest -v \
      tests/unit/test_evidence_comparison.py \
      tests/unit/test_executor_nfail.py \
      tests/integration/test_devcorpus.py::test_real_retrieval_traces_back_to_original_pdf
结果：23 passed in 10.20s，EXIT=0
```

构成：新增比较器 15 用例（13 顶层函数 + 1 处 `@pytest.mark.parametrize` 展开 3 例）+ 既有执行器 7 用例 + 真实入口集成追溯 1 用例。
原始输出：`../../01-RunnableAgent/run-evidence/v03-pytest-affected-verbose.txt`（逐例）与 `v03-pytest-affected-raw.txt`（含源码 sha256）。

> 新增文件的「13 函数 / 15 用例」演示了函数数≠用例数的机制，但**不能**用来解释历史 75 的差额。
> 按本轮范围，未为材料修改机械重跑全量套件；377 仍为历史口径。

## 4. 两个验收缺口的正反例（用户复核点 4）

| 缺口 | 修复前（原始复现） | 修复后 | 原始记录 |
|---|---|---|---|
| 原文追溯只比规范化前 40 字符 | 「前 40 相同、后文被篡改」与「空片段」**假通过** | 完整命中片段比较（事前冻结 `strip-all-unicode-whitespace-v1` 规则，只去空白、不截断）；反例必须失败；空片段不能通过；真实数据 top-1 片段 699 字符完整等于该页文本 | `v03-reproduce-weak-comparisons-v2.txt`；单测 + 集成测试 |
| 浏览器 N3 名为「完整摘要核对」但只查前缀+长度 | 「前缀相同、后半段不同」**假通过** | 完整 64 字符摘要（本次预览真实响应 + 受控报告 JSON）完全相等，逐项核对 task_id / snapshot_id / task_version；UI 16 字符前缀仅作辅助；受控反例 N3-neg 必须失败 | 同上；`v03-browser-run-v03.log`（32/32） |

**比较函数单测（15 用例）与浏览器真实运行（32/32）分别报告**，不互相替代。

**严格区分**：完整片段能回原文 = **来源可定位**；不等于片段在语义上支持准备发布的财务结论。检索结果 `support_status=candidate`，`semantic_support=unverified`（R11）。

## 5. 检索证据链（本轮未独立重跑，据实引用）

- `../../01-RunnableAgent/run-evidence/retrieval-run.json`：命令、原始返回、3 条 `candidate` 对应三份公告；语义支持标待核验。
- 规范索引完整副本 `../../01-RunnableAgent/run-evidence/isolated-index-chunks.json` 哈希 `b9546603…`，与回执/指针/构建清单一致。
- 本轮测试曾造成活动索引漂移，健康检查正确判 `recent_retrieval_success=false`；按设计回滚后恢复 true。见 `../../05-Iteration/PATH-MAP.md` §5、`v03-index-rollback.txt`。

## 6. 检索质量覆盖维度（据 RAG 规则 §4）

设计覆盖 10 类：正常相关召回 / 未命中 / 命中但不支持结论 / 错主体 / 错期间与过期版本 / 单位与否定范围 / 部分支持 / 多源冲突 / 过滤隔离 / 实际服务失败。
**当前真实数据实测仅覆盖「正常相关召回 + 错版本拒绝」两类**；其余为已设计待执行，不写成已测。

## 7. 待补（复赛口径汇总，⬜）

- 单份财报 risk_review 端到端：任务完成率、数字正确率、来源完整率、人工修改量、单份耗时（须真实分母）。
- Phase 3C.1 之后全量套件重跑计数（377 为 3B.1 时点）。
- 与通用工具直接完成的受控对照（同模型、同数据权限、同任务条件）。

## 8. 诚实原则

测试数量 ≠ 完整产品覆盖；未跑模型、未做真实人工复核、未接赛事语料须明示；首跑/重试/阻塞/未跑分别留痕；不以平均分抵消关键失败；历史数字标未独立核实时不删除、不回填。

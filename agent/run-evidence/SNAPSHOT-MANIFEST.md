# 证据快照登记（Submission v0.3 §五）

> 规则：**已有快照不覆盖成新证据**；本轮新证据一律新文件名（`v03-` 前缀 / `32of32`），旧记录原样保留。
> 复制时间统一 2026-11-06；哈希为 SHA-256 前 16 字符（完整值可用 `sha256sum` 复核）。
> 所有路径相对 `Submission/01-RunnableAgent/run-evidence/`；「原始路径」为工作区内的来源，仅在开发工作区可解析。

## 1. 旧快照（v0.1 复制，本轮未覆盖）

| 文件 | 原始路径 | 复制时间 | SHA-256 前16 | 对应 run / 版本 | 状态 |
|---|---|---|---|---|---|
| `retrieval-run.json` | `dev/finrisk/var/candidate/isolated-index/retrieval-run.json` | 2026-11-06 21:43 | `a51918ad8f0414b7` | run_id `7ed18ac41ab8`；索引 `b9546603…` | 保留；3 条 candidate，语义支持待核验 |
| `browser_check-30of30.json` | `dev/finrisk/var/browser-check-runs/run-20261106-213225/browser_check.json` | 2026-11-06 21:43 | `bf6f5903e90e810a` | Phase 3C.1 执行器，30/30 | 保留（旧版记录） |
| `chain-build-retrieve-health.log` | `var/browser-check-runs/chain-213637.log` | 2026-11-06 21:43 | `2a7610da2b8833dd` | 构建→发布→检索→健康，`b9546603…` 四处一致 | 保留 |
| `corpus_manifest.json` | `dev/finrisk/docs/corpus_manifest.json` | 2026-11-06 21:43 | `ac5eeb862be621ba` | `finrisk-public-dev / 0.1.0` | 保留 |
| `Phase3C.1-evidence-report.md` | `dev/finrisk/docs/Phase3C.1.md` | 2026-11-06 21:43 | `6080dd9791a2306d` | Phase 3C.1 六交付物 | 保留（历史报告，未按 v0.3 改写） |

## 2. 本轮新增快照（新文件名，不覆盖上表）

| 文件 | 原始路径 | 复制时间 | SHA-256 前16 | 对应 run / 版本 | 说明 |
|---|---|---|---|---|---|
| `isolated-index-chunks.json` | `dev/finrisk/var/candidate/isolated-index/chunks.json` | 2026-11-06 22:1x | **`b9546603297da683`** | 活动版本 `v1793972197730` | 规范索引完整副本；哈希与 retrieval-run/回执/健康一致。本轮测试曾使索引漂移到 `12f61f72…`，已按 `v03-index-rollback.txt` 回滚 |
| `browser_check-32of32.json` | `var/browser-check-runs/run-20261106-221147/browser_check.json` | 2026-11-06 22:12 | `a844cbc46a1d6850` | v0.3 修复后执行器，**32/32** | 新增 N0b（完整摘要 64 字符）、N3（八项断言）、N3-neg（受控反例失败） |
| `v03-reproduce-weak-comparisons.txt` | `var/submission-v03/reproduce-weak-comparisons.txt` | 2026-11-06 22:1x | `efa7c53bb19fc773` | 修复前复现 v1 | 样本不足 40 字符，未触发片段假通过；**保留不覆盖**，见 v2 说明 |
| `v03-reproduce-weak-comparisons-v2.txt` | `var/submission-v03/reproduce-weak-comparisons-v2.txt` | 2026-11-06 22:1x | `e91de6f12e7a64ae` | 修复前复现 v2 | 复现 3 处假通过：前40相同后文改 / 空片段 / 摘要后半段不同 |
| `v03-pytest-collect-raw.txt` | `var/submission-v03/pytest-collect-raw.txt` | 2026-11-06 22:1x | `23c9dbf0daca63a9` | 63 用例 collect | 含命令/解释器/pytest 9.2.0/源码指纹 |
| `v03-pytest-affected-raw.txt` | `var/submission-v03/pytest-affected-raw.txt` | 2026-11-06 22:1x | `1c24c2f091ee57ad` | 23 例通过（`-q`） | 受影响测试原始输出 |
| `v03-pytest-affected-verbose.txt` | `var/submission-v03/pytest-affected-verbose.txt` | 2026-11-06 22:1x | `8fe8686923ef46aa` | 23 passed in 10.20s（`-v` 逐例） | 逐例记录 |
| `v03-browser-run-v03.log` | `var/submission-v03/browser-run-v03.log` | 2026-11-06 22:12 | `261f6374346f5d11` | run `20261106-221147` | 浏览器真实运行完整输出 |
| `v03-index-rollback.txt` | `var/submission-v03/index-rollback.txt` | 2026-11-06 22:1x | `f9efb87b6f5e5f83` | 回滚到 `v1793972197730` | 漂移前/后哈希、健康恢复 true |
| `v03-refs-workspace.txt` / `v03-refs-package-sim.txt` | `var/submission-v03/refs-*.txt` | 2026-11-06 22:1x | `37cc7d3fa303003f` / `09768ea69ea0f21e` | 修复前 | 工作区 59/0；包模拟 22 可解析 / 37 断链（全为包外资产） |
| `v03-refs-workspace-final.txt` / `v03-refs-package-sim-final.txt` | 同上（重映射后中间态） | 2026-11-06 22:1x | `f9eb50de0efb8795` / `3aa35f99ac7f6097` | 中间态 ② | 两类均 **49 可解析 / 0 断链**。**注意：文件名沿用历史 `-final` 命名，但这是重映射后、全量 v2 材料出齐前的中间态，不是最终结果；未覆盖、未改名。最终结果见下方 `v03-refs-v2-*`。** |

### 2.1 收尾补强新增（v0.3 定稿，新文件名，不覆盖上表）

| 文件 | 原始路径 | 复制时间 | SHA-256 前16 | 对应 run / 版本 | 说明 |
|---|---|---|---|---|---|
| `v03-refs-v2-workspace.txt` | `dev/finrisk/var/submission-v03/refs-v2-workspace.txt` | 2026-11-06 收尾 | `eda2cf56410a59ae` | 最终态 ③ | `check_refs_v2.py` 工作区结果：A 112/0 + B 15/0 = **127/0，退出码 0** |
| `v03-refs-v2-package-sim.txt` | `dev/finrisk/var/submission-v03/refs-v2-package-sim.txt` | 2026-11-06 收尾 | `187ba0aa7cc62048` | 最终态 ③ | 同上，仅搬运 `Submission/` 的提交包模拟；验证前已重新复制当前目录 |
| `v03-refs-bare-backtick-classify.txt` | `dev/finrisk/var/submission-v03/refs-bare-backtick-classify.txt` | 2026-11-06 收尾 | `f5fe044726c2536c` | 时点诊断 | 裸反引号宽松扫描分类，213 项均非可点开链接；**在本行补登之前生成，按「不覆盖历史」原样保留** |

> 收尾共新增 3 份 `v03-*` 证据，`v03-*` 合计 14 份；加上 `isolated-index-chunks.json` 与 `browser_check-32of32.json`，§2 新增证据共 16 份。
> 2026-11-06 收尾已对 §1 + §2 全部 18 个已登记文件逐项复核 SHA-256 前 16 位，**全部一致，无 MISMATCH / 无缺失**。

## 3. 使用与维护

- 复核任一证据：用完整 SHA-256 对照源文件；索引副本应与 `retrieval-run.json` 的 `index_sha256` 一致。
- 新增证据：另起文件名（含版本或 run 标识），在 §2 追加一行，并同步 `../../05-Iteration/versions.md`。
- 禁止：用新结果覆盖旧快照、把历史 run 改写成新 run、把"记录已落盘"写成"本轮重新验收"。

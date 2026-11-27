# ① 可运行的智能体 Agent

> 复赛要求：具备完整核心功能，能够完成所选产业场景（财报核验与风险线索）的典型业务任务。
> 本类材料回答"这个 Agent 现在能跑、能做什么、怎么跑、证据在哪"。

## 1. 当前可运行范围（据实，非承诺）

工程内核位于 `D:/Financial Agent/dev/finrisk/`，版本 `0.4.1-phase3b1`，**零运行时依赖**（仅 Python 3.13 标准库，PDF 解析/字体/表格全部自写）。

Phase 3C.1 时点已实现并可复现的本地能力：
- F2/F3 本地 PDF 抽取与字段口径质检（Phase 2A）
- F4 确定性计算（calc 模块，公式/单位/精度可追溯）
- F6 三方核验与证据链（引用可定位）
- F7 人工复核 + 正式导出，含发布资格隔离（Phase 2B / 3A）
- 候选检索闭环：公开开发语料 → 隔离索引 → 真实 `search_docs.py` 检索 → 共用客户端校验 → 来源定位（Phase 3C.1，本次会话已实测）

本节历史测试记录：`377 passed`；Phase 3C.1 浏览器运行 **30/30**。更新后的能力边界与验证版本见 [能力登记](../00-CAPABILITY-REGISTER.md) 和 [评测台账](../06-Evaluations/00-EVAL-LOG.md)。

## 2. 入口与运行（可复现命令）

```bash
cd D:/Financial Agent/dev/finrisk
# 本地 T6 工作台（回环监听；本机浏览器访问）
.venv/Scripts/python.exe -m finrisk.cli serve

# 候选语料：构建→发布（版本化）→检索→健康（四处哈希一致）
.venv/Scripts/python.exe -m finrisk.cli corpus-build \
    --manifest docs/corpus_manifest.json --cache var/sources \
    --out var/candidate/isolated-index/chunks.json --root .
.venv/Scripts/python.exe -m finrisk.cli corpus-retrieve "净利润" \
    --index var/candidate/isolated-index/chunks.json \
    --manifest docs/corpus_manifest.json \
    --script var/candidate/search_docs.py --cache var/sources \
    --out var/candidate/isolated-index/retrieval-run.json
.venv/Scripts/python.exe -m finrisk.cli corpus-health \
    --default var/candidate/isolated-index/chunks.json \
    --manifest docs/corpus_manifest.json
```

## 3. 子目录

| 子目录 | 用途 | 状态 |
|---|---|---|
| `entrypoint/` | 运行入口说明与启动脚本（CLI / 本地 T6 / 未来极智平台入口） | 本地已就绪，平台待迁移 |
| `build/` | 可复现打包/构建脚本与构建清单 | 🟡 有 `pyproject.toml`/`requirements.lock`/`build_manifest.json`，缺一键打包 |
| `run-evidence/` | **真实跑通记录**（快照，见下方说明） | ✅ 已收集 |

## 4. run-evidence 快照说明

本目录已复制本轮关键证据（**快照，源真相在 `dev/finrisk/`**）：
- `retrieval-run.json` — 候选检索证据链（run_id、索引哈希、3 accepted 映射回 source_file、回执）
- `browser_check-30of30.json` — 真实浏览器运行 30/30 记录
- `chain-build-retrieve-health.log` — 构建→检索→健康同哈希链路原始日志
- `corpus_manifest.json` — 语料清单（含显式 `source_file` 映射契约）
- `Phase3C.1-evidence-report.md` — 六交付物证据报告

> 若源文件更新，重新复制并升版（见 `05-Iteration/versions.md`）。

## 5. 明确未接入（标 ⬜，勿写进"已完成"）

- 极智平台在线实例 / 产品前端（A5）
- A6 历史批次有真实模型调用。稳定解释、语义支持与独立人工复核仍待验证。
- A7a 已知公告 URL 具备 CLI 下载与核验机制；A7b 自动查询选报和 A7c 产品入口整合待接。

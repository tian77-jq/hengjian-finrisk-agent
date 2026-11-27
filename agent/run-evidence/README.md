# 01/run-evidence — 真实运行证据（快照）

本目录是"可运行 Agent"的**证据归集点**，便于评审/自查快速查询，不重复存放大文件（架构图、录屏见对应类目）。

## 收录清单

| 文件 | 内容 | 对应节点 | 状态 |
|---|---|---|---|
| `retrieval-run.json` | 候选检索证据链：run_id、索引哈希、3 accepted 映射回 3 份 source_file、回执 run_status=ok | N3/T9/P4 | ✅ 实测 |
| `browser_check-30of30.json` | 真实浏览器运行结果（30/30，含 N-fail 反例、诱饵 mtime 反例） | T6/前端取证 | ✅ 实测 |
| `chain-build-retrieve-health.log` | 构建→发布→检索→健康 同哈希 `b9546603…` 链路原始日志 | 全链路 | ✅ 实测 |
| `corpus_manifest.json` | 语料清单：3 份公告显式 `source_file` 映射契约、corpus_id/version | N2/N3 | ✅ |
| `Phase3C.1-evidence-report.md` | 六交付物证据报告（首跑复现/修改范围/检索证据/发布回滚/浏览器/外部 diff） | 全链路 | ✅ |

## 查询方式

- 查"检索是否真打通"：`retrieval-run.json` → `accepted` 数组（doc_key/page/corpus_version/support_status）。
- 查"发布与健康是否绑定同版本"：`chain-build-retrieve-health.log` 中 `current_file_hash` 与指针/回执哈希一致性。
- 查"浏览器受影响路径是否验证"：`browser_check-30of30.json` 的 `passed/total` 与各 `check` 项 `ok`。

## 维护

快照复制自 `D:/Financial Agent/dev/finrisk/...`，复制日期 2026-11-06。源更新后重新复制并升版记录于 `../../05-Iteration/versions.md`。

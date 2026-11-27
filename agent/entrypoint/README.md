# 01/entrypoint — 运行入口

集中存放"怎么启动这个 Agent"的入口说明与脚本，便于复赛评审一键复现。

## 当前入口（已实现）

| 入口 | 命令 | 说明 | 状态 |
|---|---|---|---|
| 本地 T6 工作台 | `python -m finrisk.cli serve` | 回环监听的网页工作台（任务入口/结果区/复核导出） | ✅ 本地可运行 |
| 工程 CLI | `python -m finrisk.cli <sub>` | extract/review/export/corpus-build/retrieve/health 等 | ✅ |
| 候选检索 | `python -m finrisk.cli corpus-retrieve` | 经真实 search_docs.py + 共用客户端校验 | ✅ 实测 |

## 待补入口（⬜，复赛平台承载）

- 极智平台（T7）上的 Agent 运行入口与任务提交界面（A5）。
- 真实模型会话入口（A6，HY4/TokenHub，需 P1/P2 授权）。
- 在线取数入口（A7，巨潮 T1）。

## 放置约定

- 启动脚本命名 `<entry>-start-v{n}.bat|.sh`；平台入口截图/录屏放 `03-DemoVideo/`。
- 每加一个入口，同步更新 `../README.md` 第 2 节命令表与 `00-INDEX.md` 的 A 系列状态。

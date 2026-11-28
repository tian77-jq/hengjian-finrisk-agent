# 衡鉴 · 财报风险线索 Agent

从财报原文抽取风险线索，并让每条结论都能指回原文某一段。

## 它解决什么

财报分析最容易犯的错是"读起来很像真的"。所以判据不是流畅度，而是**证据**：
结论能否回溯到具体段落、是否越出材料范围。

## 结构

```
agent/   可运行 Agent（抽取、核对、引用装配）
docs/    设计说明与验收记录
```

## 两个关键决定

**1. 接入评测中心时用 `native_verdict`，不重造标签。**
适配器直接调用项目自身的金标脚本。好处是判分零漂移——项目改判据，中心跟着变。
代价是评测中心的判分能力被项目实现绑住。这个交换是刻意做的：
统一判分框架的价值小于"不污染已有金标"的价值。

**2. 拒绝接入不适用自己的套件。**
`safety_guard` 测输入侧拦截，而衡鉴没有这一层——实测应拦 20 条只拒答 3 条。
适配器显式声明不支持，而不是跑一遍拿 15% 的分数。
这就是"**声明拒绝 ≠ 没跑**"的由来：低分和无能力是两件事。

## 实测

| 套件 | 用例 | 通过率 | Wilson 95% CI |
|---|---:|---:|---|
| finrisk_guard_16 | 16 | 100% | [0.8064, 1.0] |
| finrisk_dialogue_12 | 12 | 100% | [0.7575, 1.0] |
| finrisk_memory_12 | 12 | 100% | [0.7575, 1.0] |
| finrisk_memory_12_noexpand（对照组） | 12 | 91.7% | [0.6461, 0.9851] |

12 例全过写 100% 会误导：区间下界只有 0.7575，样本量本身是信息。

## 代码

这里是完整工程目录，不是示例片段。

```
src/finrisk/     领域内核、存储、计算、门禁、PDF 解析、抽取、本地工作台
tests/           2,109 个用例 / 155 个文件（unit · case · integration · property · regression · cli）
tools/           只读探针、修复前复现脚本、最小 CDP 客户端、自检工具
badcases/        错误登记表（症状 → 根因 → 责任层 → 回归用例）
docs/            设计说明、阶段验收记录；工程全记录见 docs/ENGINEERING.md
agent/           评测适配器与运行证据
```

- **374 个 Python 文件 / 89,544 行**
- **运行时零第三方依赖**：仅 Python 3.13 标准库。PDF 对象解析、字体与 ToUnicode 映射、表格还原、Chrome DevTools 客户端全部自己写，没有用第三方 PDF 库
- 测试依赖只有 `pytest` 与 `hypothesis`，不进产品

`badcases/badcases.json` 值得单独看：每条错误登记"症状 / 根因 / 责任层 / 回归用例"，`status=fixed` 但回归为空的条目会被加载器直接拒绝。

## 复现

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
.venv/Scripts/python.exe tools/dev_path.py      # 把 src 写进 venv 的 .pth，等价 editable
.venv/Scripts/python.exe -m finrisk.cli probe    # 打印版本 / 源码哈希 / 解释器
.venv/Scripts/python.exe -m finrisk.cli smoke    # 事实→计算→主张→复核→导出门禁，13/13
.venv/Scripts/python.exe -m pytest               # 全量回归（本机约 380 秒）
```

> 为什么不用 `pip install -e .`：本机 venv 是纯标准库环境，editable 安装要联网拉构建后端；`tools/dev_path.py` 只往 site-packages 写一行路径，效果等价、无网络依赖。

> 部分 `tests/regression` 与 `tests/cli` 用例需要比赛提供的真实季报 PDF（只读、不复制）。该文件不在仓库内，缺失时相关用例会报错；其余用例不联网、不读比赛材料、不启动服务。

## 已知不足

对照组（禁止上下文展开）从 100% 掉到 91.7%，说明当前记忆实现强依赖上下文字符串拼接，
一旦禁止展开就掉分。这不是判分问题，是长期记忆该做成结构化存储而我没做完。

## 安全与数据

- 不含 `.env`、API Key、私钥、数据库文件；打包前做过自动扫描。
- 不含真实客户数据与用户对话。示例为脱敏或公开来源。
- 详见 `SECURITY.md`。

## 许可

MIT（见 `LICENSE`）。第三方依赖遵循各自许可。

## 作者

田德盛 · 计算机学院 · 智科 251 · GPA 3.72 / 4.0
GitHub [@tian77-jq](https://github.com/tian77-jq) ·
作品集 <https://tian77-jq.github.io/portfolio/>

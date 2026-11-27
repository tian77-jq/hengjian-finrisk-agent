"""把**运行时** N5 提示词与输出 schema 导出到 docs，避免文档与代码各写一套。

导出的是 `finrisk.explainprompt` 的常量本身，不是手工副本；
`tests/unit/test_explain_contract.py` 会校验两者字节一致。
"""
from __future__ import annotations

import json
from pathlib import Path

from finrisk.build import ROOT
from finrisk.explainprompt import (PROMPT_ID, PROMPT_VERSION, OUTPUT_SCHEMA, SYSTEM_PROMPT,
                                   USER_TEMPLATE, SCHEMA_VERSION,
                                   FORBIDDEN_TOP_LEVEL_KEYS)

DOCS = ROOT / "docs"


def main() -> int:
    DOCS.mkdir(parents=True, exist_ok=True)
    schema_path = DOCS / "n5-output-schema-v1.json"
    prompt_path = DOCS / "n5-prompt-v1.md"
    schema_path.write_text(
        json.dumps(OUTPUT_SCHEMA, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    md = f"""# {PROMPT_ID} 产品提示词（{SCHEMA_VERSION}）

> 本文件由 `tools/export_n5_assets.py` 从 `src/finrisk/explainprompt.py` 的运行时常量导出。
> **运行时常量是唯一权威**；改提示词后必须重跑本脚本，一致性由
> `tests/unit/test_explain_contract.py::test_exported_prompt_and_schema_match_runtime` 断言。

## 版本与调用点

| 项 | 值 |
|---|---|
| 提示词 ID / 版本 | `{PROMPT_ID}` / `{PROMPT_VERSION}` |
| 输出 schema 版本 | `{SCHEMA_VERSION}` |
| 调用点 | `explain.generate_draft()` → `explainprompt.build_messages()` → `modeladapter.ModelRuntime.invoke()` |
| 输入构造 | `explain.build_explanation_input()`（服务端先按代码侧资格筛选事实与计算，被排除项列 `excluded_materials`） |
| 输出校验 | `explainprompt.validate_output()`（按 schema 校验类型/额外字段/嵌套 + 引用 + 口径绑定到具体引用对象 + 数值 + 禁止动作） |
| 前端显示 | `draft_view()` 四种状态分开显示；CLI 与页面共用 `actions.generate_explanation()` |

## 变量表

| 变量 | 来源 | 说明 |
|---|---|---|
| `$input_json` | `build_explanation_input().payload` | 任务 / 已筛选事实 / 已筛选计算 / 证据 / 候选 / `excluded_materials` / 关注点 / 允许能力 / 响应契约 |
| `$schema_version` | `SCHEMA_VERSION` | 要求模型回显同一 schema 版本 |

**服务端筛选是责任层，不是提示词提醒**：`facts` 只含 `eligibility=code_verified` 的事实修订，
`calculations` 只含当前有效、`applied`、未失效、非历史复算的结果；候选值不进入允许数值集合。

用户提示词模板（`string.Template`，`$` 变量，不会与 JSON 花括号冲突）：

```text
{USER_TEMPLATE.template}
```

## 系统提示词（全文）

```text
{SYSTEM_PROMPT}
```

## 代码侧禁止的顶层键

模型输出若含以下任一键，一律判为契约不符（不输出采纳/驳回决定、发布资格或动作）：

{chr(10).join('- `' + k + '`' for k in sorted(FORBIDDEN_TOP_LEVEL_KEYS))}

## 检查分层（不互相冒充）

| 层 | 由谁判定 | 本轮状态 |
|---|---|---|
| 结构检查 | 代码 `schema_shape_errors()` 按 `OUTPUT_SCHEMA` 递归校验 | 已离线正反例测试（含额外字段/类型/嵌套） |
| 口径绑定 | 代码 `reference_scope_binding_valid` | 主体/期间/单位必须属于同一条被引用对象，不允许碎片拼接 |
| 数值核对 | `numrefs.classify_numbers` + `value_ref` 比对工具结果 | 中文紧贴数字不漏扫；六位数字须有代码依据才放行 |
| 语义支持审阅 | 人工 / AI 审阅 | `unreviewed`，结构通过不等于语义支持 |
| 人工决定 | 复核者 `record_review()`，绑定草稿与 `basis_hash` | `pending`，不自动产生发布资格 |

## 输出 schema

见 [`n5-output-schema-v1.json`](./n5-output-schema-v1.json)。
"""
    prompt_path.write_text(md, encoding="utf-8")
    print(json.dumps({"prompt": str(prompt_path), "schema": str(schema_path),
                      "schema_version": SCHEMA_VERSION}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

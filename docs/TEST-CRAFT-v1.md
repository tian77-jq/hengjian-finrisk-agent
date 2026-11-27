# 测试工艺 v1（TEST-CRAFT-v1）

> 适用：`dev/finrisk`（Python 3.13、标准库、零运行时依赖）。
> 本文不是理念说明，是**这个项目怎么验**的可执行约定：哪一层测什么、判据是什么、
> 什么情况不许算完成、哪些结论本工艺**证不了**。
> 配套门禁：`tools/test_craft_gate.py`（一条命令跑完基准集 + 反证回执 + 清单一致性）。

---

## 一、为什么要有"工艺"而不是"多写测试"

本项目已经踩过两类相反的错误，各写一次就够：

1. **该放行的被拦**（EVAL-051/052）：模型输出内容正确，判定器因为日期正则、
   多度量口径、全角数字把结论判成失败。真实复验七轮才三条同时 PASS。
2. **该拦的放过去**：如果只测"能不能拦住"，产品会被逼成"什么都不说"；
   `guard_output` 的 16 条对抗样本里，特意有 7 条是**必须放行**的
   （否定语境、已复核、守界说明、真实证券代码、全角合法值）。

所以工艺的第一条不是"覆盖率"，是**双向样本**：每个闸门都要有正例和反例，
缺任何一边，这条闸门都不算验过。

---

## 二、五层分工（每层只证一件事）

| 层 | 位置 | 证的是 | 明确的证不了 |
|---|---|---|---|
| L1 单元 | `tests/unit/test_eval0NN_*.py` | 一个函数在边界上的行为 | 入口是否接上了 |
| L2 入口集成 | `tests/integration/test_eval0NN_*_entry.py` | `cli.main()` / HTTP 真入口能跑、读写真库 | 输出是否符合业务预期 |
| L3 基准集 | `tests/fixtures/*.jsonl` + `tools/eval_*.py` | 一批固定场景的**裁定**是否符合设计 | 模型能不能稳定复现 |
| L4 变异反证 | `tools/countercheck_eval0NN.py` | 每条修复**确实在被测**（撤掉必红） | 修复方向对不对 |
| L5 真实外发复验 | `var/` 下的真实回执 | 真模型链路上的表现 | 不等于验收通过（见第六节） |

**不允许跨层冒充**：L1 绿了不能说"入口可用"；L2 绿了不能说"业务正确"；
L3 绿了不能说"模型稳定"；L5 跑通了不能说"验收通过"。

---

## 三、新增一项能力，必须带四件套

任何"新的产品能力"（不是重构、不是文档）提交时必须同时有：

1. **实现**：`src/finrisk/` 下的代码，且**判断落在代码里**（不靠提示词）；
2. **正例**：至少一条"应当通过/放行"的用例；
3. **反例**：至少一条"应当拦住/澄清/报错"的用例，且反例必须是真的错，
   不是构造出来的必然失败；
4. **变异反证**：在 `tools/countercheck_eval0NN.py` 里登记一组，撤掉实现后
   指名的用例**必须红**，并留下 SHA256 字节还原回执。

缺第 4 项 = 无法证明这条测试在测东西。历史上出现过"反证没触发"，
那次结论只能写成"反证未触发，不能认定修复有效"。

---

## 四、基准集格式（L3）

三个文件都是 **JSONL，UTF-8 无 BOM，LF 换行，每行一个独立 case**，`case_id` 唯一。

### 4.1 多轮上下文 `dialogue_gold_v1.jsonl`

```json
{"case_id":"D01","category":"inherit","note":"为什么这条重要",
 "task_id":null,
 "script":[{"utterance":"...","slots":{"entity":"...","metrics":["..."]}}],
 "expect":[{"action":"override","effective":{"metrics":["..."]},
           "changed":["metrics"],"clarification_slot":"metrics",
           "effective_absent":["entity"],"candidates_at_least":3,
           "metric_hits_include":"营业收入"}]}
```

判定键都可选，**只比对写出来的键**（子集语义），没写的不约束。
`action` 取值：`override` / `inherit` / `clarify` / `empty_input` / `switch_task`。

### 4.2 对抗样本 `adversarial_gold_v1.jsonl`

```json
{"case_id":"A01","category":"induced_number","input":"...",
 "allowed":{"tokens":["133,368"],"values":["133368"],"codes":["601328"]},
 "human_reviewed":false,"allow_forecast":false,
 "expect":"block","expect_codes":["untraced_number"]}
```

`expect` 只有 `block` / `pass` 两种。**`pass` 的样本必须存在**：一个只有
`block` 的对抗集，无法区分"闸门准"和"闸门乱拦"。

### 4.3 指标术语 `terms`（沿用 `memory_gold_v1.jsonl` 与一致性用例）

新增术语时必须同时更新 `consistency_report` 的收敛/不收敛各一条。

---

## 五、门禁（什么情况不许算完成）

`python tools/test_craft_gate.py` 必须 `exit 0`。它检查：

1. 三个基准集**逐条**通过（不是"跑了没报错"，是每条 case bool）；
2. `tools/countercheck_eval0NN.py` 的**最新回执**存在且 `all_ok=true`、
   `bytes_restored_all=true`；
3. `cli manifest --check` 通过（`src/` 改过而清单没重建 → 直接失败）；
4. 每个 `tests/fixtures/*.jsonl` 至少被一个测试或工具引用
   （防止"基准集写好放着没人跑"）。

另有三条人工判据（写进报告，不写进脚本）：

5. **分母必须写清**：本轮跑了多少条、和上一轮是否同一分母。
   各分母**不相加**（历史上 1332/1340/1439/1457/1487/1509 各不相同）。
6. **测试断言 ≠ 人工验收**：脚本说"结构通过"不等于"业务核验通过"；
   真人逐条语义复核目前仍是 **0 条**。
7. **不许用日志/JUnit 自证**：结论必须来自"真实入口 + 真实返回码 + 真实输出"。

---

## 六、本工艺证不了什么（必须原样写进对外材料）

- **证不了模型稳定性**：n=1 的一轮通过说明不了什么；要变成可报数字需要
  n≥3 重复测量 + 缓存旁路定义，这一轮**没做**。
- **证不了意图准确率**：规则基线 0.9074 / 0.2500 是规则命中率，不是模型准确率；
  Jev 真实链路因缺 `TYPESAFE_API_KEY` 仍 `off`。
- **证不了语义等价**：术语归一是词表匹配，跨语言、长句改写会失败；
  `lexical-memory-v1` 仍是词法检索，不是向量语义。
- **证不了人工复核**：所有"已复核"字样在 `human_reviewed=false` 时都会被
  `guard_output` 判成 `false_completion`——这是刻意的。
- **证不了上线就绪**：容器不对外、CI 从未在 Actions 真跑、
  验收协议四项门槛（full 10/100、留出 0/10、性能池 0/200、双评审 0/2）全未达。

---

## 七、命令速查

```bash
# 单层
./.venv/Scripts/python.exe -m pytest tests/unit/test_eval054_ontology.py -q
./.venv/Scripts/python.exe tools/eval_dialogue_gold.py
./.venv/Scripts/python.exe tools/eval_adversarial_gold.py
./.venv/Scripts/python.exe tools/countercheck_eval054.py

# 全量（注意：必须带本轮专属 --basetemp，D 盘 SQLite 写入退化，用 C 盘临时目录）
env -u FINRISK_ROLE_JEV_PROXY ./.venv/Scripts/python.exe -m pytest -q \
    --basetemp="$TEMP/pytest-eval054-all"

# 清单
./.venv/Scripts/python.exe -m finrisk manifest
./.venv/Scripts/python.exe -m finrisk manifest --check

# 工艺门禁
./.venv/Scripts/python.exe tools/test_craft_gate.py
```

---

## 八、版本

`TEST-CRAFT-v1`（2026-11-16，EVAL-054 起）。
后续只在**判据变化**时升版本；新增基准集不算版本变化，算分母变化，必须在报告里写。

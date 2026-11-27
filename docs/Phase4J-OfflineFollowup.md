# Phase 4J 离线补全（2026-11-08）

承接 `215b254` 后的未提交工作，用户要求继续三项最小修复。本轮不调用真实模型、不读取凭据、不调整1200上限、不降低0.80，也不改人工复核及发布资格。初赛单Agent/F1–F7边界保留，范围集中F5前的意图判断与失败诊断。

## 事实更正

历史三次 `finish_reason=length` 证明那些固定条件下发生截断，不能单凭这一点推导“输出契约必然过大”。输入消息摘要一致能证明重建身份，但输入字符/token比不是输出token计数；三个简短示例也不能证明1200必然够用。两种过强归因都撤回，原失败记录不覆盖。实际需要、冗长或重复等原因仍待有界真实证据。

旧问题集已有read选项，因此不能断言“没有scoped_only就只能选unknown”。历史c1/c3缺少逐问题原始答案，无法确定unknown或非法答案等具体分支。新增选项是受限、可追溯的候选表达实验，不是已证明的真实模型修复效果。

## 实现

1. `ModelResult.output_diagnostics` 和失败草稿 `failure.output_diagnostics`：DeepSeek/HY4非正常结束仍为invalid_format、items为空；记录finish_reason、正文长度、脱敏内容摘要、限长首尾、代码围栏和JSON可解析性。完整脱敏在截取前执行，避免凭据跨预览边界泄漏；未知顶层键只记数量，固定schema键白名单展示，防自由文本绕过限长。摘要标注redacted_content；既有响应含完整凭据即拒绝的保护保留。HY4空正文+length也保留诊断。JSON可解析（含数组/null）不是schema通过或成功。
2. `scoped_only`：仅在产品入口携带当前registry且允许read.facts时提供；模型明确选择后固定归一化read，保留answer_view中的原始choice及概率。完整范围校验、指纹、空选/冲突/缺答案、低置信、适用性、澄清及unknown/mixed门禁仍生效；不以对象选择正确自动修补unknown。解释/修改任务的范围修饰不改成read，不作关键词路由。`intent-cfg-3`、产品请求`jev-intent-depth-v5`用于追溯；原legacy命令不增加范围能力。
3. `answer_view`及目标/深度/triage沿用上一提交已实现字段。新增服务、真实回环HTTP及同进程CLI正反对照，通过独立SQLite连接回读raw choice、概率、target picks与归一化候选；九张业务表快照不变、生成模型派发0，替身永久test_double=true。同进程CLI不冒充子进程模型验收。
4. `tools/estimate_output_budget.py`保留历史消息摘要核身，改用真实scope引用及口径构造短样本，并实际执行当前validate_output。删除无依据的金额比较/成因示例；输出exact_output_tokens=null、semantic_support=unverified、supports_output_budget_conclusion=false。仅打开原SQLite的只读备份，在临时副本分析，关闭备份连接后再清理，防Windows文件占用。该工具只分析历史案例，不进入产品运行时。

## 验证与首错

解释器：`dev/finrisk/.venv/Scripts/python.exe`，测试cwd：`dev/finrisk`。完整命令、基线字节副本、JUnit及结果保存在仓库忽略目录；定位入口 `.git-local/phase4j-followup-current.txt`。对应run为`.git-local/phase4j-offline-followup-20261108T133132/`。

- 原有未提交截断/草稿用例及相邻流程先跑基线，见baseline.xml。
- 先补正反例再修：red.xml记录6个首跑失败，其中1个是新增测试使用不存在的write.fact能力，改用现有correct.fact；其余包括别名未贯通、截取前未脱敏及自由键未限长，均在责任层修复。原失败保留。
- 三入口首跑6例失败在测试把model配置读成decision内部字段；现有审计把model存于payload顶层，修断言路径，无产品契约变更。见entry.xml。
- 相邻定向回归见directed.xml，最终新增子集见narrow-final.xml；不合并为全量。
- 离线估算工具实际跑历史j4.db：两组消息摘要一致，三档短样本均通过当前契约；不将其换算值记作真实输出token需求。工具首跑暴露SQLite上下文不自动关闭连接造成Windows清理失败，改closing后成功，原输出output-size.txt及修后output-size-fixed.txt均保留。
- 最终全量、源码身份、保护文件及清单复核结果以本轮run的final-verification.json和最终JUnit为准；报告不在正文自引用docs_hash。

## 原书教训、交付边界

贺兰有灵的“第二处”定位与内容混淆：本轮只把模型选择映射为当前清单中的真实引用，不猜序号或补全操作。砼智销的“持久化成功却保存错值”：断言raw choice/归一化候选/目标与独立回读一致，避免日志存在就算通过。旧评测数量/HTTP200冒充任务正确：本轮明确区分传输替身、真实HTTP入口、同进程CLI、历史真实回执和当前真实模型。

本轮没有新的真实Jev/DeepSeek/HY4输出，故不声称真实选择准确率提升、截断原因已定、人审完成或复赛完整产品通过。平台、MCP、赛事资料和正式发布均不扩展。后续若进行真实复测，应另冻结调用数/输入/版本并计数，不能把本轮离线通过当作真实质量。


## 最终实测与运行条件

最终全量 **953 tests / 0 failures / 0 errors / 0 skipped / 333.796s**，
pytest退出码0。源代码哈希`bd7fc3c74d9e642c26ffff526413187ae82524a8ce8b71c06e5a4961117c908a`运行前后一致，默认模型off。
运行条件为`PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`，命令：

```
.venv/Scripts/python.exe -m pytest tests --basetemp <run>/full-utf8-temp --junitxml <run>/full-utf8.xml -v
```

保留首轮全量 **948 passed / 5 failed / 3 warnings**（full.xml/full.txt，pytest退出码1）。
5例均在既有test_devcorpus，涉及无encoding的Path.read_text及子进程UTF-8输出被父进程按GBK解码。
用未修改HEAD `215b254`的隔离worktree执行同5例：`PYTHONUTF8=0`时5失败；
`PYTHONUTF8=1`时5通过、退出码0。默认GBK下的检索编码兼容性缺口属于既有问题，
本轮没有修改devcorpus/devretrieval或其原测试，不能把UTF-8下通过说成默认GBK缺陷已修。
首次基线GBK命令的PowerShell包装在Pop-Location后未转发pytest退出码，故该次以JUnit的5失败为证，
不将包装返回0误作测试通过；后续命令均显式保存并转发退出码。

新增最终子集43/0/0/0；较早定向182通过属于其执行时点，不与全量相加。6份新入口回执均为
jev-intent-depth-v5且test_double=true。原始答案/归一化候选/独立回读三方核对，真实模型外发0。

另查既有`docs/phase4f-live-evidence.json`：一份历史n5-explain-v2、单条目generated草稿
记录completion_tokens=1068；它不是当前版本新调用，也不是通用最小需求，说明不能用任意短样本
的字符粗估代替真实生成长度。新的真实Jev选择增益、截断正文和完整语义支持仍待后续有界复测。

八维判定为CONDITIONAL_PASS：三项离线交付有实现和行为证据；正确性限于替身/校验与入口合同，
证据和首错保留；953条回归明确UTF-8运行条件；有命令/版本/源码身份；Key未读取、保护规则哈希不变；
变更均可对应本轮请求；不声称真实模型质量或默认GBK兼容性已通过。

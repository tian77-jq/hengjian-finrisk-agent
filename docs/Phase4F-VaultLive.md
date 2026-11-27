# Phase 4F：Windows凭据读取与首次真实模型联调

2026-11-07。本轮由Codex接续本地实施，复用现有路由、确定性内核、草稿状态机与人工门禁。WorkBuddy会话中的模型不计入以下产品调用。初赛2026-11-06 13:29提交稿不改写，三模型分工是后续演进。

本轮目标是安全读取用户已经保存的三条凭据，通过产品后端验证真实API，再验证公开季报的一项F5解释。未部署极智平台、未连接MCP、未导入赛事方语料、未确认任何正式财务结论。

## 实现与边界

- `credentials.py`：按显式`credential_source=windows`使用当前Windows用户的Credential Manager，只允许固定provider对应的`FinancialAgent/DeepSeek`、`FinancialAgent/TokenHub`、`FinancialAgent/Jev`；不枚举其他目标。状态查询不构造Python密钥字符串。真正请求时后端解码指定blob，原生缓冲清零并释放；Python字符串不承诺可彻底擦除。
- 固定目标缺失或无权访问即不可用，不回退其他凭据。原`env`通道保留且默认行为不变。TokenHub Key不能用于DeepSeek官方端点。
- `run_with_key.py --from-vault`不提示重输、不把Key导出到子进程环境；只传非敏感配置，由子进程的后端适配器读取指定目标。前端、命令参数、Git不接收Key。
- 三个provider适配器使用同一凭据读取接口；异常脱敏同时接收本次请求内存中的Key，解码后的凭据回显也拒绝，不把Key反射为输出。
- 新增显式`thinking_mode`，空值保留厂商默认。小规模经济档联调用`disabled`，不强制高思考开销；模式纳入草稿复用身份，改变模式不能复用旧身份草稿。
- 新角色费用仍为`observe`，不要求用户预填金额；有限调用数、超时、关闭开关和HY4显式门禁继续生效。未知费用是未知，不能记为免费。
- 配置示例仍默认`off`且`ALLOW_REAL=false`。一次成功不把默认启动改成付费模式。

Windows凭据保护适用于当前用户；同一Windows账号下的其他程序可能读取该账号的Generic Credentials。这不是针对同用户恶意程序的隔离承诺，迁移平台需使用平台自己的秘密管理。

## 真实调用与失败保留

可纳管的非敏感回执见[phase4f-live-evidence.json](phase4f-live-evidence.json)。完整原始离线测试、首错记录和本地运行库位于本机`.git-local/vault-live-20261107T203608/`及`var/vault-live-20261107.db`，运行库和预算账本不纳入Git。

三家首次探针均由`actions.model_probe`通过真实适配器调用，每家1次，无自动重试、`test_double=false`：

- DeepSeek官方：`deepseek/direct`，`deepseek-flash`，输入40、输出5 token。官方短model ID未登记到旧TokenHub价目表，费用如实未知。
- Jev：`typesafe/jev`，`jev-1.14.0`，输入341、输出23 token。目录价估计USD 0.00001432；不是平台账单。
- HY4：`hy4/tokenhub`，`hy4`，输入35、输出6 token。目录价估计CNY 0.000318；不是平台账单。

以上探针源码`c7d014f72d127f90d064a21d3e35eca169258e8aee8eadbaf62e465205076998`。只证明这些时点的凭据、协议响应和基本格式，不代表持续健康、业务质量或三模型组合任务验收。

F5使用原有公开交行季报PDF，sha256=`442abf9f2b92f22a66b645ee40661b6f356dfe5ec82ff227f7f4177ae29c0d1f`，任务`TSK-d6593a17afa8e4eb`。按实际先后保留：

1. CLI首次输出因GBK无法编码字符而失败；配置UTF-8重跑导入成功，未改PDF/事实值来绕过输出错误。
2. 第一份F5配置缺鉴权头名称和响应映射，被产品前置检查拦截；外发0次。后续补齐已核实的非敏感配置。
3. 第一轮真实F5达到2000 token上限，`finish_reason=length`，返回失败。适配器原来丢弃此类失败的usage；复现4条后修复为保留provider返回的usage，状态仍失败、拒绝内容仍不成为草稿。历史本次缺失用量不反填、不伪造。
4. 第二轮缩到一个关注指标，4096 token上限，API返回正常JSON（输入8184、输出2507），但输出字段自造，被schema门禁拦截。根因是DeepSeek的`json_object`只保证JSON语法，N5实际消息里未提供完整输出schema；HY4请求里另带结构化schema不能替DeepSeek补此缺口。
5. `build_messages()`加入完整可信`OUTPUT_SCHEMA`，位于system消息；服务端校验不变，产品prompt升`n5-explain-v2`。新增直接检查DeepSeek实际请求body的回归，修前失败、修后通过，不用事后补字段/模板伪装成功。
6. 第三轮真实F5成功生成1项现金流/利润解释：输入8997、输出1068 token，7.410秒；结构、引用、主体/期间/单位及数字检查通过。`EXD-2a3bd301b14afd71`，源码`ae73d54ecdb31ba649a964cdcc8761d19d20af950e2bdb429cb5c77a5af3d444`。后续补充思考模式复用隔离与构建字段注释，最终全量回归绑定最终源码，不能把先前真实调用回执改绑到新hash。

本轮总外发6次：DeepSeek4次（探针1、F5三轮），Jev1次、HY4 1次。自动重试0次；人工有依据地修复后再发的调用分别计数。目录价的两种币种不相加；DeepSeek费用未知且第一次F5用量缺失，不能据当前回执声称“总费用为0”或给出完整总账单。

## 持久化、语义与正式发布

新进程经`actions.explanation_view`独立回读为`generated`，`test_double=false`，结构与数值均`passed`，但`semantic_support=unreviewed`、`human_decision=pending`。回读与正式预览前后的SQL dump完全相同。

模型生成前后事实行数11、计算6、复核0、report_snapshot2不变（两份是导入过程的草稿快照，不是模型导出）。独立正常工作区正式预览纳入0项、复核总行数0；没有调用正式导出、没有伪造人工接受事件。行数稳定本身不证明每个字段不变，本报告不作此扩大推断。

草稿描述经营现金流212,631百万元、归母净利润74,262百万元、比值2.8633倍；possible_causes/hypotheses中的减值准备、存贷款变动属于待核实机制。特别是“更可能来自口径差异”等相对判断尚无本公司分项证据支撑，不能采纳为已确认成因。当前代码检查仅证明其覆盖的字段、算术和引用条件，真实人工独立验收仍未进行。

这正对照《Agent开发经》的两类教训：砼智销的“HTTP/保存成功但业务事实错”要求独立回读和语义复核；贺兰/宁夏灵游的“局部意图牵动全局”要求模型只输出草稿、不能改事实/复核/发布资格。接口成功不等于F1–F7或比赛整体验收完成。

## 回归与版本

最终全量离线回归：778 tests / failures 0 / errors 0 / skipped 0 / 270.699s，exit 0。源码`e576e93f2364dca8c2af2b3fa67917f80983f23e924c717dbcc28625e65f376d`，运行前后源码一致。原始命令/日志/JUnit：`.git-local/vault-live-20261107T203608/vault-live-full-final-20261107T205914500126/`。首轮全量778项中1失败（旧测试写死n5-explain-v1），保留原日志；更新为实际v2预期后完整重跑，不相加两轮数量。

已保留：usage丢失修前4失败；N5 schema回归首次测试夹具遗漏mock导致凭据不可用，修正测试夹具后明确复现缺schema；thinking复用身份修前1失败。90项受影响回归已通过。一次受限沙箱回环网络WinError10013记录独立保留，解除本地网络限制后通过，未弱化302拒绝跳转与目的主机零命中的断言。

`build_manifest.json`的`model_mode=none`/`real_call_verified=false`为旧静态构建兼容字段，不是本机账户运行健康判定，不因过去成功硬改为恒true。真实调用资格、回执来源、时间、源码、模型和草稿状态以本轮回执及工作区为准；默认运行模式仍off。

## 复现与下一步

在`D:/Financial Agent/dev/finrisk`，当前用户已经保存凭据，无需重新发送或展示Key。非敏感配置见[model-connection.example.ps1](model-connection.example.ps1)，DeepSeek现默认示例指向用户选择的官方端点，三个来源为windows。先dot-source示例（仍off），检查后仅对所需角色显式启用；示例内的CLI命令是注释，不会自动消费。`tools/run_with_key.py --from-vault`保留原CLI/HTTP共用业务路径。

下一步应做一组小型真实任务对照：Jev的否定/更正/混合意图及指代，DeepSeek解释质量与证据支持，HY4同材料专项对照；分别记录成功、失败、应澄清、用量和未知费用。不能用本轮三个短探针代替角色能力比较，也不能默认每次三模型串联。之后再验收真实工作台自然语言入口及平台迁移，避免继续只扩写Submission材料。

官方协议核对入口：[DeepSeek思考模式](https://api-docs.deepseek.com/guides/thinking_mode/)、[TokenHub思考模式](https://cloud.tencent.com/document/product/1823/131208)、[HY4模型调用](https://cloud.tencent.com/document/product/1823/132252)、[Jev Quickstart](https://docs.typesafe.ai/introduction/quickstart)。本地安全与源码检查不等于服务方账单审计。

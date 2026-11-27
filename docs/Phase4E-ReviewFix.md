# Phase 4E独立审查修复与接手记录

本轮由用户要求Codex接替额度耗尽的WorkBuddy继续实施。承接Git HEAD `9b0e143`及其未提交修改，不把此前`c7f8f0d`的只读快照当当前HEAD，不覆盖AGENTS.md/DEVELOPMENT_ACCEPTANCE_RULES.md既有修改。

## 范围与结果边界

修复本地模型评测路由、角色/workspace预算、旧账本迁移/损坏识别、探针结果和凭据保护。保留事实、PDF、计算、人工复核和正式导出内核。真实provider调用0次；没有读取真实Key，所有测试使用合成凭据。平台、真实模型质量和真实人工语义验收未验证。

用户在实施期间明确无需具体金额预算，以三模型分工降本。因此新角色配置默认`cost_policy=observe`：金额上限可选、保留费用/usage记录与次数/超时/重试/关闭开关，未提供费用时标未知。旧单模型`cap`配置兼容保留，可显式选择cap并给金额。此更新取代旧任务中的正金额预算前置，不会自动开启real或发起请求。

## 具体变化

- `routing.py`：LIVE_EVALUATION显式目标角色；HY4评测与离线对照共用独立门禁；明确的HY4意图不改派其他付费角色；独立HY4策略次数上限同时落在最终派发配置。workspace限制与角色cap分开，非法数值不回退宽松默认。
- `modeladapter.py`：共享的WorkspaceBudget类型；角色/币种与workspace分别检查。旧的无role配置仍走保守总量限制，每任务上限仍在同一task跨角色共享。SQLite完整状态原子发布；正常读用只读连接、不建表修复损坏；旧版本迁移保留活动源文件直到完整新库原子替换，用SQLite协调并发。缺active但有历史/迁移残留时阻断，不按mtime猜测历史。
- 持久v3状态验证版本、必要字段、计数/金额类型、非负/有限值、预占明细与合计；旧版本转换前也验证，避免bool/负值被转换成合法金额。未知reservation拒绝结算，重放核对身份；测试建历史先reserve再settle。
- `actions.py`：关闭模式派发0；Jev探针只用固定公开句；必需答案缺失/unresolved不能成功；DeepSeek/HY4探针须返回预期JSON，HY4携带小型probe输出schema。注入探针永久标test_double且不充当真实费用；workspace限额也进入意图与解释运行时。
- `providers.py`：默认传输只接受对应官方HTTPS主机，拒绝URL凭据/查询串及重定向。离线测试只能显式注入受控传输。异常去除指定凭据并限长，不以Key长度决定是否保护。凭据被移除时不继续发送。
- `tools/run_with_key.py`：用户本机无回显输入；受控角色/入口/db参数；只转发必要OS/明确产品配置，不转发其他Key及任意PYTHONPATH；密钥只进产品子进程环境，不进argv/磁盘/全局环境；不支持回显时停止。支持首版DeepSeek解释入口的显式配置桥接，HY4仍只经独立评测。它不是加密凭据库，短会话结束后需重新输入。

## 首错与独立反例

接手首跑114例中4失败：启动器parse_args错误退出行为、两个漏填鉴权头的测试夹具，以及off探针错误记派发。独立新增15例首跑14失败，暴露版本/负数/缺字段/预占合计、损坏读修改、迁移残留猜测、无来源结算、空答案、解释路径漏workspace注入。

随后4个传输反例全失败（不合规HTTP/主机/查询串、短凭据异常泄露）；旧版本非法值4例中3失败；HY4策略次数上限1例失败。所有原始输出保留在独立run目录，不覆盖。

实施过程中曾引入SQLite连接未显式关闭的Windows文件句柄问题；已修复。初始化不用受环境限制的硬链接，采用SQLite协调后原子安装。竞争与迁移硬退出均通过真实子进程验证，测试源文件在安装前保持有效。

## 证据状态

本地完整证据根：仓库`.git-local/codex-review-fix-20261107T191911/`。包含接手文件字节快照、HEAD清单、每轮唯一run目录下的output.txt、run.json、JUnit；验证器不转发真实凭据。本地回环HTTP测试需要获准的本机网络能力，沙箱内WinError10013不当作产品成功。

最终全量：**753 tests / 0 failures / 0 errors / 0 skipped / 390.992s，exit 0**。证据目录为上述本地根下`full-observe-final-20261107T195122591550/`，包含`junit.xml`、`output.txt`、`run.json`；运行前后source_hash均为`287ec39d5c804436047091c635aca67bb2117ea25b92d8c73ed329768d926da6`，`source_unchanged=true`。测试期间未修改源码/测试/工具。

前一次全量`full-final-20261107T194201161399/`为748例、1失败（损坏账本错误文案与旧断言不兼容，禁止重置行为本身正确），原件保留；恢复原有“禁止静默重置”文案后，再包含用户新增费用策略的5例重跑。历史678、748和当前753分别绑定自己的版本，不累计。

最终报告/配置示例收尾后重新生成manifest，并单独重跑test_build.py验证字节身份；这与全量结果分别登记，不把文档补记冒充再次全量。默认Git diff会将CRLF报告成尾随空白，保留原文件字节策略、不做全库格式化；按cr-at-eol复核另记。真实模型/浏览器人工交互/人工语义验收/平台仍未运行。

对于此前Phase4E三份81字节的first-run文件，目前不足以证明报告所述具体首错，保留文件和自述，标“原始失败日志未找到”。不得补造历史。WorkBuddy本次review-fix的既有pre-fix/post-fix记录保留，新证据另存。Git接管中的22例临时克隆演练仍属既有记录，本轮不冒充独立重跑。

## 接入步骤与停止点

非敏感配置模板见[model-connection.example.ps1](./model-connection.example.ps1)。默认关闭、零预算、不自动运行命令。官方依据：
- https://api-docs.deepseek.com/ ：原厂请求名deepseek-flash，不能与TokenHub命名空间/Key混用。
- https://docs.typesafe.ai/introduction/quickstart ：Jev的state/questions map和凭据入口。
- https://git-scm.com/docs/gitignore ：忽略规则不移除已有追踪或历史泄露。

用户准备Key可与离线修复并行。用户本机输入Key并明确启用角色后，无需再提交具体金额预算；先只读model-check、再单次经济档probe、再一份真实财报F5解释、再Jev语义样本；HY4复杂专项/对照仍显式切换独立门禁。HTTP200、结构合法、语义正确、人工复核、正式导出及平台接入分别判断。

`FINRISK_ROLE_*`供角色探针与意图入口，旧`FINRISK_MODEL_*`仍供F5解释；启动器的DeepSeek explain-generate会将所选角色配置显式映射到该旧入口，仅影响子进程，不改全局环境或默认启用。未使用启动器时必须自行按实际消费入口配置。Key存在不自动授权消费；重启/健康查询不付费。

### PowerShell凭据保存入口（用户后续要求）

`tools/configure_credentials.ps1`供用户在本机终端运行，通过Read-Host -AsSecureString及CredWriteW保存到当前Windows用户的普通凭据。固定目标为FinancialAgent/DeepSeek、FinancialAgent/TokenHub、FinancialAgent/Jev；不接受Key参数、不写项目文件或环境变量、不请求API。空输入跳过；已有目标默认不覆盖，须用户明确选择替换。`-SelfTest`只操作随机命名合成凭据，完成保存/回读/空值拒绝/清理，已在Windows PowerShell验证通过。初次自检发现依赖OS环境变量的检测不适合工具受限环境，改为OS平台API判断后通过；没有访问真实目标。

凭据保存不等于接口接通，现有产品后端尚未接入凭据管理器读取。等用户保存完成后再实施指定目标读取和真实联调，不枚举其他凭据，不让开发工具输出Key。该辅助工具新增后单独更新manifest与相关检查，之前753例全量保留其原源码版本含义。

## 初赛与历史教训对应

服务T4/N5及J2/J4/J5：砼智销“局部35/35而整题失败”对应入口到实际派发的wire测试；“曾经成功冒充当前健康”对应密钥移除/关闭/重启与持久额度回读。贺兰有灵的局部改动越界对应本轮只改模型/预算边界，保留财务与发布内核。检索命中/JSON合法均不证明财务语义支持。没有以本地修复代替J3平台Workflow/知识库/MCP证据，也没有从测试数量推算业务收益或比赛得分。

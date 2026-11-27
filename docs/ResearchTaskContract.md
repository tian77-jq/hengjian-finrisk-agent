# 投研任务增量契约

状态：A1/A2/B1/B2/B3 已实现（2026-11-12，见文末「实现状态」）；B4–B7 未实现。本文描述 `invest_research` 最小范围，不替代 `DomainModel.md`、`Invariants.md`、`Transaction.md` 和 `TestPlan.md`。

## 用户任务和范围

同一发行人、两份不同报告期的公开定期报告；首个完整验收指标为年初至报告期末累计营业收入。任务的主报告期用于确定研究锚点，每份文档另有自身的报告期。任务类型 `wealth_edu` 保留后续设计，不允许用虚构发行人或日期填入现有财报任务结构。

## 新增语义

以下均为待实现契约，并非已存在的数据结构：

- **ResearchContext**：任务、版本、研究问题、发行人、所选指标、截止日期、报告身份集合及其确认状态。
- **ReportIdentity**：发行人、上市标的、报告类型、报告期、来源定位、确认方式及状态。文件哈希只证明字节身份，文件名和用户选择只提供候选信息。
- **ResearchPair**：任务内本期与基期的事实修订引用、指标、比较关系、依据摘要、可比性及原因。已有 `ComparisonBasis` 的三列表头与时点比较语义保持不变。
- **ResearchSelection**：明确选中指标、必要计算依赖、允许引用的事实和证据，以及排除原因；模型输入、计算、展示和导出读取一致的裁定。

具体类型、存储及迁移方式须经现有消费者核对后确定。引用由服务端解析，跨任务、错主体、未知修订或不可用事实不得进入计算。

## 文档与事实

2026 年三季报中披露的上年同期数值属于 2025 年事实，但该文件身份仍为 2026 年三季报。不同报告期不以版本号表示；确有更正或重述时保留文件及修订关系。

同一事实键从多个来源得到同值时保留出处关系；不同值且缺少明确更正关系时保留冲突候选，不由导入顺序决定有效值。原有人工确认或拒绝不因重抽而静默覆盖。任务内引用隔离沿用现有 F01；不能将其他任务的复核资格复制过来。

## 比较、生成与交付

比较分别检查主体、指标、口径、币种、单位、调整状态和期间窗口。现有 `SPEC-004` 保持包含披露同比的原有语义；若需要仅凭两个直接披露值计算同比，应另行注册规格并经过现有计算、确认和结果期检查。零基数、负基数、缺失与不可比分别记录。

模型接收选中范围及必要依赖，负责理解和生成；代码负责引用解析、计算、版本和门禁。完整回答、逐断言核验与可交付投影分开。来源定位、算术一致、语义支持、人工复核不能相互冒充。

资料包的预览摘要须绑定研究上下文、文档、事实修订、比较、计算及复核依据。依据变更后旧预览不得提交。自动化演练复核不能当作真人复核，未审内容和缺口须可见。

## 验收约束

至少覆盖：两报告期身份独立；导入顺序反转及冲突；本期与基期对调；累计与单季、母公司与合并口径差异；只选收入时范围外资产不进入结论且必要基期保留；事实修订后依赖失效；旧预览拒绝；旧库与既有 risk_review 可回读。需从实际服务、CLI、HTTP、浏览器、导出和独立回读分别取证；当前均未验证。

## 实现状态（2026-11-12，A1/A2/B1/B2/B3）

已实现（以测试与证据为准，不做超出证据的声明）：

- **A1 业务规则表**：`task_profiles.py` 有限显式注册表；`TaskType` 增加 `invest_research` / `wealth_edu` 身份位；`Workspace.new_task(task_type=…)` 按注册表路由——未知类型拒绝、不默认 risk_review；`wealth_edu` 入口未开放并给出原因。状态区分 `entry_open` / `implemented` / `supported_metrics` / `model_available` / `real_task_accepted`，不允许一个布尔值掩盖差异。
- **A2 存储（schema v6）**：新增 `research_context`（版本化追加，同 (task, version) 重复保存拒绝）、`research_pair`（本期/基期事实修订引用 + 可比性）；`document` 增加身份确认三列（`identity_status` / `identity_confirmed_by` / `identity_source_refs_json`）。迁移非破坏性：v5 旧库升级后旧行保留、身份如实落 pending，不迁移时伪造确认；risk_review 既有链路不读新列，行为不变。
- **A2 引用**：`research.py` 定义 `ReportIdentity`（确认状态 pending/ambiguous/confirmed_rule/confirmed_human；已确认必须带来源定位，不用文件哈希顶替）、`ResearchContext`（发行人一致性强制）、`ResearchPair`（受控关系枚举）。`store.research`（ResearchRepo）保存/读取；`save_pair` 在仓储层做最后存在性与跨任务核对。
- **B1 文档身份**：`import_document(..., report_identity=…)`——invest_research 必须提供与研究上下文一致的文档身份（缺失拒绝、错主体拒绝、不静默取任务期）；doc_id/variant 作用域改用文档自身主体/类型/报告期；同期间更正版 reimport 生成新 variant 并按同作用域最新 variant 写 `supersedes_doc_id`；同字节复用不降级也不覆盖既有身份状态。`persist_report` / `ingest_report` 透传。risk_review 未传身份保持既有行为。
- **B2 可比性裁定**：`research_service.resolve_pair`——本期/基期按完整语义键（字段代码+期间窗口+类型+口径）定位，不按列表下标或"最新一条"；多候选 pending 不静默择一；主体/口径/调整状态/币种/单位分别检查并给出具体原因；未确认事实可登记比较关系但计算被拒（保存 ≠ 使用）。
- **B3 计算规格**：`SPEC-R01`（两期直接披露值同比）注册为独立规格——不要求披露同比存在；基期必须 FACT 引用（推导值 → out_of_scope）；零/负基数不计算、不取绝对值；结果期来自本期。SPEC-004 语义不变。期间策略 `prior_year_same_window` 支持两角色（无 disclosed_yoy）输入。
- **测试**：`tests/unit/test_task_profiles.py`（6）、`tests/integration/test_research_storage.py`（8）、`tests/integration/test_research_document_identity.py`（5）、`tests/integration/test_research_comparability.py`（9）。既有受影响回归（schema/服务/文档/计算语义）通过（见本轮 run 证据）。

未实现（后续按 B4→B7 顺序，不做平行发明）：

- **B4 模型解释**：研究上下文选择与章节配置接入现有 ExplanationInput/routing/provider 链；完整回答、逐断言核验、可交付投影三分。
- **B5 资料包/导出**：研究模板、预览摘要绑定研究上下文版本与文档身份、依赖门禁复用。
- **B6 入口**：CLI/HTTP/工作台页面接入（服务端共用 research_service，只读视图走 api）。
- **B7 验收**：真实公开样本、浏览器演练、真人逐断言语义复核；`real_task_accepted` 仍为 False，模型链路未对研究任务做任何真实调用验收。

### 2026-11-12 独立复验增量

研究指标 `revenue_ytd` 现在映射抽取事实字段 `revenue`，不再要求测试自造同名事实字段。不同独立披露的同语义观察进入候选关系，保留原有效修订与新证据；待处理差异使比较 pending。计算入口重新解析比较并检查任务、关系及当前修订，拒绝用利润等其他事实伪装收入比较。

单位解析支持分别声明的单位与币种字段，保留原始声明；缺币种或非人民币不假定 CNY。用缓存的 2025Q3、2026Q3 两份真实公开 PDF，在独立 drill 库完成抽取、登记、研究上下文、比较和代码计算，得到 8.0182%。证据位于 `.git-local/sol-research-real-extract-20261112/two-reports-result.json`。这是限定样本的离线后端路径，模型调用 0；HTTP/CLI/浏览器研究入口、真人语义复核与正式导出仍未验收。

待补的约束包括报告身份与研究上下文的完整服务绑定、候选处理后的失效传播、研究选择范围与模型及导出摘要贯通。不能据此宣称 B2/B4–B7 全部完成。

### 只读入口增量

新增 `research-view --db ... --task ... --json` 和需令牌的 `GET /api/research/view?task_id=...`，共用 `api.research_view`，展示当前研究上下文、文档身份、期间和比较引用；不自动计算或调用模型，未提供上下文返回 context_missing。研究创建/导入的 CLI 与 HTTP 写入口、研究工作台及模型解释仍未完成，profile 的 implemented 保持 false。

登记拒绝相同字节被重标为另一报告期，持久化前校验 Report 起止期间与 ReportIdentity 一致；有已登记上下文时，导入必须属于其报告身份范围。研究上下文保存校验真实任务类型、发行人、上市标的及已支持指标。旧的版本存储测试曾使用未支持的资产指标；现改为合法收入问题变更，并另测未支持范围拒绝，保留版本追加与重复版本拒绝断言。

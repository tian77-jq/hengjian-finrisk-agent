# 工作流执行与业务结果增量契约（EVAL-066）

本增量落实EVAL-065的类型、选择、输入传递及状态问题；不替代已有领域/事务/发布规约。模型仍负责理解与生成，确定性节点只核覆盖范围，语义和人工资格独立。

1. `FinancialSelection`由当前任务、已确认focus、现有指标定义及真实引用依赖构建一次；抽取、计算清单、模板和核验读取同一份。它是工作流的受控focus选择，不声称已实现自然语言目的理解，也未修复assistant路径“只问出处却扩到同比”的问题。业务版本变化、跨任务缓存拒绝。
2. 研究比较复用`api.research_view`与`research_service.resolve_pair`，先按共享`document_scope_reasons`检查当前上下文要求的报告身份集合。保存比较不触发计算；同比仍经SPEC-R01和原计算入口。
3. `Workspace.calculation_binding_reasons`经同一FactRef/CalcRef解析器、注册CalcSpec和纯计算引擎核验存储快照及结果。按输入角色比较快照，不依赖仓储排序；输入金额与结果比例不要求相同单位。未知规格、过期/失效/历史/不完整快照、篡改结果或期间仍拒绝。该方法不写计算、审计或人工复核。
4. SkillSpec声明`result_policy`：status、blocked、suitability、wealth、scan或opaque。未知策略与非法输出拒绝；opaque只表示业务未核验，不升级为satisfied。引擎不扫描中文文案推断状态。
5. Step分开记录execution_status与business_status。必需上游blocked/needs_info/failed阻断依赖；允许消费partial必须在Node显式声明。当前仅允许字段取证/研究比较消费来源元数据不完整的partial盘点，原始缺口继续出现在总业务结果。
6. RunReport.status保留为旧调用者的执行状态别名，并标status_semantics=execution_only；新消费者读取business_status与delivery_status。文件写入不表示正式发布或真人复核。可选节点关闭与真实故障分别记录，后者保留optional_failures。
7. 辅助检索需明确问题才启用；未授权出网时仅使用已绑定本地通道。外部检索需要问题与显式开关。重算是写操作，必须确认且当前链有重算节点。产品链不绑定财报任务，页面只提交其真实产品上下文或明确演练样例。
8. HTTP输出只含节点结果及可追溯selection，不再返回Workspace/Task内部对象repr。工作台分别显示执行、业务、交付状态；任务计数按服务视图字段渲染，异步切任务或链后的旧响应不得覆盖当前页面。

9. N4同样审计当前计算绑定；失效、快照篡改、结果缺失均不计applied。全无可用计算为blocked，混合有效/失效为partial，后续解释节点未声明消费partial，故不能继续。页面依据服务器已声明的task_type/line，在发请求前提示并禁用错配链；直接HTTP仍独立拒绝。busy与类型禁用分别管理，切换业务不意外重开在途按钮。

范围外：统一总对话入口、@业务路由、理财领域模型问答、Jev全局业务分类、真实产品原文、平台/MCP、真人验收。本增量修复确定性工作流，不将模板当模型，不将“runnable”或“completed”当完整产品通过。

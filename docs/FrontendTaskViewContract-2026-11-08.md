# 工作台任务视图与对象清单绑定（2026-11-08）

`GET /api/task-view?task_id=...` 在同一个 SQLite 读取事务中提供 task、facts、claims、reports、完整 calculations、referables、registry_hash、basis_hash、view_digest、loaded_at。referables 的 ordinal/ref_id/revision_no 来自 `actions.referable_registry`，顺序与事实列表一致。registry_hash 是现有 20 位清单指纹，不是导出预览的 64 位 digest。解释草稿文件不在该 SQL 快照中；完整计算列表与结论关联列表共用 calculation_view 格式；view_digest 覆盖 SQL 视图内容，包括复核事件和产物状态，loaded_at 不进入摘要。它不等于导出预览摘要。

工作台 `POST /api/assistant/run` 增加 `view_binding`，包含 task_version、registry_hash、basis_hash，当前工作台另外传 view_digest，服务端校验复核与产物变化。旧绑定不传新增 view_digest 时兼容此前协议。服务端在调用意图判断前，从同一个数据库读取事务重新生成清单和依据并比较；缺字段或类型错误返回 400，内容变化返回 409，不调用意图判断。返回 409 后页面保留输入，要求用户重新选任务核对。旧 HTTP/CLI 调用不传 view_binding 时仍按既有行为执行，不享受此页面绑定保证；显式传 null 不视为旧调用。

本地 HTTP 写入和视图读取共用工作台锁；模型网络等待不持锁。首次校验后若发生更改，依赖现有判断后与生成前/返回时依据复核，不能宣称锁覆盖网络调用或跨进程写入。当前支持模型 off 和离线替身验证，不代表真实模型质量已验证，也不等于人审或正式导出验收。

本次修复还隔离导出预览的迟到响应，展示可展开的完整 64 位预览摘要，并将旧解释生成控件改为带入右侧主入口确认范围。G1–G5 缺少独立执行记录时明确显示 not_recorded，不从计数推断全局通过。

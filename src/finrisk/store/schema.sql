-- finrisk schema v4
-- 约定：所有时间为 ISO8601 字符串；Decimal 以字符串存储（禁止 REAL）。
-- v1 → v2（非破坏性）：calc_input 增补完整口径列；calculation 增加 historical；
--                      review 增加 seq。旧行保留，`snapshot_complete=0` 显式标记为不完整。
-- v2 → v3（非破坏性）：review 增加 source（复核来源）；claim 增加 metric_code（按指标原子化）；
--                      新增 report_snapshot / fact_candidate / assumption。
--                      旧复核按 reviewer 前缀回填 source，`rule:` 系一律降为 rule，
--                      **不再作为正式人工复核的充分依据**，但审计记录保留。
-- v3 → v4（非破坏性）：新增 workspace_meta（工作区模式，建库时写入、之后只读）；
--                      report_snapshot 增加 workspace_mode。旧快照标为 `unknown`，
--                      即"生成于模式隔离之前"，不计为正式核验报告；
--                      旧库迁移为 normal，库内既有的 test 复核事件保留但不放行。

CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- v4：工作区级配置。只有受控启动入口能写，用来隔离"正式"与"演练"。
CREATE TABLE IF NOT EXISTS workspace_meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task (
    task_id      TEXT PRIMARY KEY,
    task_type    TEXT NOT NULL,
    issuer_id    TEXT NOT NULL,
    listing_id   TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end   TEXT NOT NULL,
    period_type  TEXT NOT NULL,
    report_type  TEXT NOT NULL,
    focus        TEXT NOT NULL,          -- JSON 数组
    data_asof    TEXT NOT NULL,
    state        TEXT NOT NULL,
    version      INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run (
    run_id           TEXT PRIMARY KEY,
    task_id          TEXT NOT NULL REFERENCES task(task_id),
    status           TEXT NOT NULL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    started_at       TEXT NOT NULL,
    ended_at         TEXT
);

CREATE TABLE IF NOT EXISTS document (
    doc_id           TEXT PRIMARY KEY,
    task_id          TEXT NOT NULL REFERENCES task(task_id),
    listing_id       TEXT NOT NULL,
    report_type      TEXT NOT NULL,
    period_start     TEXT NOT NULL,
    period_end       TEXT NOT NULL,
    variant_no       INTEGER NOT NULL,
    file_id          TEXT,
    file_sha256      TEXT,
    byte_size        INTEGER,
    page_count       INTEGER,
    source_url       TEXT,
    announcement_id  TEXT,
    disclosure_ts    TEXT,
    audit_status     TEXT,
    parse_status     TEXT NOT NULL,
    parser_name      TEXT,
    parser_version   TEXT,
    obtained_at      TEXT,
    supersedes_doc_id TEXT,
    -- v6（feature23）：文档身份确认。哈希只证明字节身份；「这份文件是什么」的
    -- 判定状态单独记录，未确认（pending）的身份不得作为有效登记参与比较。
    identity_status            TEXT NOT NULL DEFAULT 'pending',
    identity_confirmed_by      TEXT,
    identity_source_refs_json  TEXT,
    UNIQUE (task_id, listing_id, report_type, period_start, period_end, variant_no)
);

CREATE TABLE IF NOT EXISTS evidence (
    evidence_id  TEXT PRIMARY KEY,
    task_id      TEXT NOT NULL REFERENCES task(task_id),
    doc_id       TEXT NOT NULL REFERENCES document(doc_id),
    page         INTEGER NOT NULL,
    block_type   TEXT NOT NULL,
    bbox         TEXT,
    quote        TEXT NOT NULL,
    quote_sha256 TEXT NOT NULL,
    section_title TEXT,
    locator_hint TEXT,
    obtained_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fact (
    fact_id      TEXT PRIMARY KEY,
    task_id      TEXT NOT NULL REFERENCES task(task_id),
    field_code   TEXT NOT NULL,
    entity_id    TEXT NOT NULL,
    basis        TEXT NOT NULL,
    adjustment   TEXT NOT NULL,
    period_start TEXT NOT NULL,
    period_end   TEXT NOT NULL,
    period_type  TEXT NOT NULL,
    unit_code    TEXT NOT NULL,
    currency     TEXT NOT NULL,
    semantic_key TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    UNIQUE (task_id, semantic_key)
);

CREATE TABLE IF NOT EXISTS fact_revision (
    revision_id     TEXT PRIMARY KEY,
    fact_id         TEXT NOT NULL REFERENCES fact(fact_id),
    task_id         TEXT NOT NULL REFERENCES task(task_id),
    revision_no     INTEGER NOT NULL,
    origin          TEXT NOT NULL,
    doc_id          TEXT,
    column_label    TEXT,
    comparison_json TEXT,
    raw_text        TEXT,
    raw_value_str   TEXT,
    normalized_value TEXT,
    unit_code       TEXT NOT NULL,
    currency        TEXT NOT NULL,
    evidence_id     TEXT,
    status          TEXT NOT NULL,
    confirmation    TEXT NOT NULL,
    ambiguity_flags TEXT NOT NULL DEFAULT '[]',
    derived_from_calc TEXT,
    note            TEXT,
    revision_hash   TEXT NOT NULL,
    supersedes      TEXT,
    created_at      TEXT NOT NULL,
    UNIQUE (fact_id, revision_no)
);

CREATE TABLE IF NOT EXISTS calculation (
    calc_id      TEXT PRIMARY KEY,
    task_id      TEXT NOT NULL REFERENCES task(task_id),
    spec_code    TEXT NOT NULL,
    spec_version TEXT NOT NULL,
    formula      TEXT NOT NULL,
    result       TEXT,
    unit_code    TEXT,
    precision    INTEGER NOT NULL,
    rounding     TEXT NOT NULL,
    status       TEXT NOT NULL,
    reason       TEXT,
    tolerance    TEXT,
    code_version TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    invalidated  INTEGER NOT NULL DEFAULT 0,
    historical   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS calc_input (
    calc_id      TEXT NOT NULL REFERENCES calculation(calc_id),
    role         TEXT NOT NULL,
    kind         TEXT NOT NULL,
    ref_id       TEXT NOT NULL,
    revision_no  INTEGER,
    snapshot_value TEXT NOT NULL,
    unit_code    TEXT NOT NULL,
    -- v2 增补：完整口径快照（旧行为 NULL，读取时标为 legacy_incomplete）
    currency        TEXT,
    entity_id       TEXT,
    period_start    TEXT,
    period_end      TEXT,
    period_type     TEXT,
    source_value    TEXT,
    source_unit_code TEXT,
    snapshot_complete INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (calc_id, role)
);

CREATE TABLE IF NOT EXISTS claim (
    claim_id       TEXT PRIMARY KEY,
    task_id        TEXT NOT NULL REFERENCES task(task_id),
    claim_type     TEXT NOT NULL,
    text           TEXT NOT NULL,
    seq            INTEGER NOT NULL,
    support_status TEXT NOT NULL,
    review_state   TEXT NOT NULL,
    model_meta     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    superseded_by  TEXT,
    -- v3：这一条结论对应哪个确定性指标（按指标原子化，便于只拒绝其中一项）
    metric_code    TEXT
);

CREATE TABLE IF NOT EXISTS claim_ref (
    claim_id    TEXT NOT NULL REFERENCES claim(claim_id),
    kind        TEXT NOT NULL,
    ref_id      TEXT NOT NULL,
    revision_no INTEGER NOT NULL DEFAULT -1,   -- -1 表示不适用（calc/document）
    PRIMARY KEY (claim_id, kind, ref_id, revision_no)
);

CREATE TABLE IF NOT EXISTS review (
    review_id          TEXT PRIMARY KEY,
    task_id            TEXT NOT NULL REFERENCES task(task_id),
    claim_id           TEXT NOT NULL REFERENCES claim(claim_id),
    claim_version      INTEGER NOT NULL,
    review_basis_hash  TEXT NOT NULL,
    decision           TEXT NOT NULL,
    reviewer           TEXT NOT NULL,
    note               TEXT,
    created_at         TEXT NOT NULL,
    stale              INTEGER NOT NULL DEFAULT 0,
    seq                INTEGER NOT NULL DEFAULT 0,    -- 任务内稳定递增序（v2）
    -- v3：事件来源。只有 human 构成正式人工复核资格；rule/test/system 都不算。
    source             TEXT NOT NULL DEFAULT 'unknown'
);

-- v3：正式报告/草稿的发布快照。文件发布前先冻结纳入范围，提交时再校验一次。
CREATE TABLE IF NOT EXISTS report_snapshot (
    snapshot_id    TEXT PRIMARY KEY,
    task_id        TEXT NOT NULL REFERENCES task(task_id),
    kind           TEXT NOT NULL,              -- draft | formal
    task_version   INTEGER NOT NULL,
    digest         TEXT NOT NULL,              -- 纳入结论 + 依据摘要 + 文档哈希 的摘要
    included       TEXT NOT NULL,              -- JSON: [{claim_id, metric_code, basis, review_id, source}]
    excluded       TEXT NOT NULL,              -- JSON: [{claim_id, metric_code, reasons}]
    documents      TEXT NOT NULL,              -- JSON: [{doc_id, sha256, variant}]
    review_sources TEXT NOT NULL,              -- JSON: 本快照实际依赖的复核来源集合
    status         TEXT NOT NULL,              -- prepared | published | conflict | superseded
    file_path      TEXT,
    created_at     TEXT NOT NULL,
    published_at   TEXT,
    -- v4：这份产物是在什么模式下生成的。unknown = 生成于模式隔离之前，不计为正式核验报告。
    workspace_mode TEXT NOT NULL DEFAULT 'unknown'
);

-- v3：重抽与人工结果冲突时留下的待处理候选，不静默择一
CREATE TABLE IF NOT EXISTS fact_candidate (
    candidate_id   TEXT PRIMARY KEY,
    task_id        TEXT NOT NULL REFERENCES task(task_id),
    fact_id        TEXT NOT NULL REFERENCES fact(fact_id),
    doc_id         TEXT,
    field_code     TEXT NOT NULL,
    candidate_value TEXT,
    candidate_raw  TEXT,
    reason         TEXT NOT NULL,
    status         TEXT NOT NULL,              -- pending | accepted | discarded
    created_at     TEXT NOT NULL
);

-- v3：分析假设独立存放，不覆盖披露事实、不参与正式计算与导出
CREATE TABLE IF NOT EXISTS assumption (
    assumption_id  TEXT PRIMARY KEY,
    task_id        TEXT NOT NULL REFERENCES task(task_id),
    fact_id        TEXT NOT NULL REFERENCES fact(fact_id),
    base_revision  INTEGER NOT NULL,
    base_value     TEXT,
    assumed_value  TEXT NOT NULL,
    reason         TEXT NOT NULL,
    author         TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS patch (
    patch_id       TEXT PRIMARY KEY,
    task_id        TEXT NOT NULL REFERENCES task(task_id),
    target_ref     TEXT,
    changed_fields TEXT NOT NULL,
    preserved_fields TEXT NOT NULL,
    expected_version INTEGER NOT NULL,
    reason         TEXT NOT NULL,
    recompute_scope TEXT NOT NULL,
    origin_utterance TEXT,
    status         TEXT NOT NULL,
    idem_key       TEXT,
    payload_hash   TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency (
    task_id      TEXT NOT NULL,
    operation    TEXT NOT NULL,
    idem_key     TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    result_ref   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (task_id, operation, idem_key)
);

CREATE TABLE IF NOT EXISTS audit (
    event_id   TEXT PRIMARY KEY,
    task_id    TEXT,
    run_id     TEXT,
    kind       TEXT NOT NULL,
    payload    TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_object (
    file_id      TEXT PRIMARY KEY,
    task_id      TEXT,
    kind         TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    byte_size    INTEGER NOT NULL,
    rel_path     TEXT NOT NULL,
    state        TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    published_at TEXT
);

CREATE TABLE IF NOT EXISTS tool_execution (
    exec_id     TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL,
    task_id     TEXT NOT NULL,
    node        TEXT NOT NULL,
    tool_id     TEXT NOT NULL,
    params_redacted TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    ended_at    TEXT,
    status      TEXT NOT NULL,
    error_class TEXT,
    retry_of    TEXT,
    result_ref  TEXT
);

CREATE INDEX IF NOT EXISTS ix_fact_task ON fact(task_id);
CREATE INDEX IF NOT EXISTS ix_rev_fact ON fact_revision(fact_id, revision_no);
CREATE INDEX IF NOT EXISTS ix_calc_task ON calculation(task_id);
CREATE INDEX IF NOT EXISTS ix_claim_task ON claim(task_id);
CREATE INDEX IF NOT EXISTS ix_review_claim ON review(claim_id);
CREATE INDEX IF NOT EXISTS ix_audit_task ON audit(task_id);
CREATE INDEX IF NOT EXISTS ix_snapshot_task ON report_snapshot(task_id, kind);
CREATE INDEX IF NOT EXISTS ix_candidate_task ON fact_candidate(task_id, status);

-- v6（feature23）：第 2 类投研的版本化研究上下文与比较关系。
-- 纯新增表：旧行不补造新语义；旧 risk_review 任务不写这些表，行为不变。
CREATE TABLE IF NOT EXISTS research_context (
    context_id      TEXT PRIMARY KEY,
    task_id         TEXT NOT NULL REFERENCES task(task_id),
    version         INTEGER NOT NULL,
    question        TEXT NOT NULL,
    issuer_id       TEXT NOT NULL,
    identities_json TEXT NOT NULL,   -- ReportIdentity 列表（含身份确认状态与来源定位）
    metrics_json    TEXT NOT NULL,   -- selected_metric_codes（受控枚举，见 task_profiles）
    data_asof       TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    UNIQUE (task_id, version)
);

CREATE TABLE IF NOT EXISTS research_pair (
    pair_id           TEXT PRIMARY KEY,
    task_id           TEXT NOT NULL REFERENCES task(task_id),
    context_version   INTEGER NOT NULL,
    metric_code       TEXT NOT NULL,
    relation          TEXT NOT NULL,  -- 受控枚举：same_period_last_year 等（research.PAIR_RELATIONS）
    current_fact_id   TEXT NOT NULL REFERENCES fact(fact_id),
    current_revision  INTEGER NOT NULL,
    base_fact_id      TEXT NOT NULL REFERENCES fact(fact_id),
    base_revision     INTEGER NOT NULL,
    basis_hash        TEXT NOT NULL,
    comparability     TEXT NOT NULL,  -- comparable / incomparable / pending
    reasons_json      TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    UNIQUE (task_id, context_version, metric_code, relation)
);

CREATE INDEX IF NOT EXISTS ix_rctx_task ON research_context(task_id, version);
CREATE INDEX IF NOT EXISTS ix_rpair_task ON research_pair(task_id, context_version);

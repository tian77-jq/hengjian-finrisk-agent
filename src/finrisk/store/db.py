"""SQLite 存储与迁移。单文件 + WAL；写事务短持有（见 docs/Transaction.md）。

注意：不把文件系统与数据库当作同一个原子事务；文件侧走 store/files.py 的补偿协议。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = "6"

# v1 → v2 需要补的列（旧库就地 ALTER，不重建、不丢数据）
_V2_COLUMNS = {
    "calc_input": [
        ("currency", "TEXT"),
        ("entity_id", "TEXT"),
        ("period_start", "TEXT"),
        ("period_end", "TEXT"),
        ("period_type", "TEXT"),
        ("source_value", "TEXT"),
        ("source_unit_code", "TEXT"),
        ("snapshot_complete", "INTEGER NOT NULL DEFAULT 0"),
    ],
    "calculation": [("historical", "INTEGER NOT NULL DEFAULT 0")],
    "review": [("seq", "INTEGER NOT NULL DEFAULT 0")],
}

# v2 → v3 需要补的列
_V3_COLUMNS = {
    "review": [("source", "TEXT NOT NULL DEFAULT 'unknown'")],
    "claim": [("metric_code", "TEXT")],
}

# v3 → v4 需要补的列
_V4_COLUMNS = {
    "report_snapshot": [("workspace_mode", "TEXT NOT NULL DEFAULT 'unknown'")],
}

# v5 → v6 需要补的列（feature23：第 2 类投研的文档身份确认状态）
# 旧行统一落 `pending`：历史文档从未做过「这份文件是什么」的身份确认，
# 标 pending 是如实陈述（未确认 ≠ 确认为任务期），不补造新语义；
# risk_review 既有链路不读这些列，行为不变。
_V6_COLUMNS = {
    "document": [
        ("identity_status", "TEXT NOT NULL DEFAULT 'pending'"),
        ("identity_confirmed_by", "TEXT"),
        ("identity_source_refs_json", "TEXT"),
    ],
}



def connect(path: str | Path, *, readonly: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if not readonly:
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _schema_sql() -> str:
    return (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}


def _upgrade_to_v2(conn: sqlite3.Connection) -> list[str]:
    """非破坏性迁移：只 ADD COLUMN + 回填序号，不删表、不改旧值。"""
    done: list[str] = []
    for table, cols in _V2_COLUMNS.items():
        existing = _columns(conn, table)
        for name, decl in cols:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                done.append(f"{table}.{name}")
    if not done:
        return done
    # 旧复核事件没有 seq：按 (created_at, rowid) 回填，只为了有稳定的展示顺序；
    # 回填前已存在的记录保持 stale 语义不变。
    conn.execute(
        "UPDATE review SET seq = ("
        "  SELECT COUNT(*) FROM review r2"
        "  WHERE r2.task_id = review.task_id AND r2.claim_id = review.claim_id"
        "    AND (r2.created_at < review.created_at"
        "         OR (r2.created_at = review.created_at AND r2.rowid <= review.rowid))"
        ") WHERE seq = 0")
    done.append("review.seq:backfilled")
    return done


def _upgrade_to_v3(conn: sqlite3.Connection) -> list[str]:
    """非破坏性迁移：补来源/指标列，并按 reviewer 前缀回填历史复核来源。

    这里**不改写、不删除**任何历史复核事件；只是把"这条事件是谁写的"标清楚。
    `rule:` 系列（Phase 2A 的 `rule:phase2a`）被降为 `rule`——审计保留，
    但不再能充当正式人工复核。没前缀的存量事件标为 `unknown`，同样不予放行。
    """
    done: list[str] = []
    for table, cols in _V3_COLUMNS.items():
        existing = _columns(conn, table)
        for name, decl in cols:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                done.append(f"{table}.{name}")
    if not done:
        return done
    conn.execute(
        "UPDATE review SET source='rule'"
        " WHERE source='unknown' AND (reviewer LIKE 'rule:%' OR reviewer LIKE '%:rule')")
    conn.execute(
        "UPDATE review SET source='test'"
        " WHERE source='unknown' AND reviewer LIKE 'test:%'")
    rows = conn.execute(
        "SELECT source, COUNT(*) AS n FROM review GROUP BY source").fetchall()
    done.append("review.source:backfilled(" +
                ",".join(f"{r['source']}={r['n']}" for r in rows) + ")")
    return done


def _upgrade_to_v4(conn: sqlite3.Connection) -> list[str]:
    """非破坏性迁移：登记工作区模式，并给旧快照标上"生成于隔离之前"。

    旧库一律迁成 `normal`（**不**因为库里有 test 事件就偷偷改成演练工作区）：
    那些 test 事件在新规则下不再构成复核资格，此前由它们生成的"正式报告"
    会在下次判定时变成 invalidated——这是应有的结果，不是被删掉的历史。
    """
    done: list[str] = []
    for table, cols in _V4_COLUMNS.items():
        existing = _columns(conn, table)
        for name, decl in cols:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                done.append(f"{table}.{name}")

    row = conn.execute("SELECT value FROM workspace_meta WHERE key='mode'").fetchone()
    if row is None:
        counts = conn.execute(
            "SELECT (SELECT COUNT(*) FROM review WHERE source='test') AS test_reviews,"
            "       (SELECT COUNT(*) FROM report_snapshot WHERE kind='formal'"
            "        AND status='published') AS formal_snapshots").fetchone()
        now = _now()
        conn.execute("INSERT INTO workspace_meta(key,value,updated_at) VALUES(?,?,?)",
                     ("mode", "normal", now))
        conn.execute("INSERT INTO workspace_meta(key,value,updated_at) VALUES(?,?,?)",
                     ("mode_origin", "migrated_v3", now))
        conn.execute("INSERT INTO workspace_meta(key,value,updated_at) VALUES(?,?,?)",
                     ("mode_note",
                      f"该库创建于模式隔离之前：既有 test 复核 {counts['test_reviews']} 条、"
                      f"已发布 formal 产物 {counts['formal_snapshots']} 份。"
                      "test 事件在正常工作区不再构成人工复核资格，"
                      "此前由其生成的正式报告不再有效；历史记录保留可查。", now))
        done.append("workspace_meta:mode=normal(migrated)")
    conn.execute("UPDATE report_snapshot SET workspace_mode='unknown'"
                 " WHERE workspace_mode IS NULL OR workspace_mode='unknown'")
    return done


def _upgrade_to_v6(conn: sqlite3.Connection) -> list[str]:
    """非破坏性迁移：文档身份确认三列 + 两张 research 新表。

    新表由 migrate 顶部的 `executescript`（IF NOT EXISTS）创建，这里只补列。
    不回填任何「已确认」状态：旧文档的身份确认必须走真实核对入口，不迁移时伪造。
    """
    done: list[str] = []
    for table, cols in _V6_COLUMNS.items():
        existing = _columns(conn, table)
        for name, decl in cols:
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                done.append(f"{table}.{name}")
    return done


def _now() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


def migrate(conn: sqlite3.Connection) -> str:
    """建表 + 记录 schema 版本 + 就地升级。

    注意：`executescript` 会隐式提交，不能包在显式事务里；
    语句本身都是 `IF NOT EXISTS`，重复执行是幂等的。
    """
    conn.executescript(_schema_sql())
    row = conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
    if row is not None and row["value"] not in ("1", "2", "3", "4", "5", "6"):
        raise ValueError("Unsupported schema version")
    if "comparison_json" not in _columns(conn, "fact_revision"):
        conn.execute("ALTER TABLE fact_revision ADD COLUMN comparison_json TEXT")
    if row is None:
        conn.execute("INSERT INTO schema_meta(key,value) VALUES('version',?)", (SCHEMA_VERSION,))
    elif row["value"] != SCHEMA_VERSION:
        if row["value"] == "1":
            _upgrade_to_v2(conn)
            _upgrade_to_v3(conn)
            _upgrade_to_v4(conn)
            _upgrade_to_v6(conn)
        elif row["value"] == "2":
            _upgrade_to_v3(conn)
            _upgrade_to_v4(conn)
            _upgrade_to_v6(conn)
        elif row["value"] == "3":
            _upgrade_to_v4(conn)
            _upgrade_to_v6(conn)
        elif row["value"] in ("4", "5"):
            _upgrade_to_v6(conn)
        conn.execute("UPDATE schema_meta SET value=? WHERE key='version'", (SCHEMA_VERSION,))
    row = conn.execute("SELECT value FROM schema_meta WHERE key='version'").fetchone()
    return row["value"]


class Store:
    """一个 Store = 一个 SQLite 文件 + 一个文件区目录。"""

    def __init__(self, db_path: str | Path, *, files_root: str | Path | None = None,
                 mode: str | None = None):
        from .files import FileStore
        from .repo import (AssumptionRepo, CalcRepo, CandidateRepo, ClaimRepo, DocumentRepo,
                           EvidenceRepo, FactRepo, FileRepo, IdemRepo, ResearchRepo,
                           ReviewRepo, RunRepo, SnapshotRepo, TaskRepo, ToolExecRepo)

        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = connect(self.path)
        self.schema_version = migrate(self.conn)
        self.mode, self.mode_origin = self._init_mode(mode)

        self.files_root = Path(files_root) if files_root else self.path.parent / "files"
        self.tasks = TaskRepo(self)
        self.documents = DocumentRepo(self)
        self.evidence = EvidenceRepo(self)
        self.facts = FactRepo(self)
        self.calcs = CalcRepo(self)
        self.claims = ClaimRepo(self)
        self.reviews = ReviewRepo(self)
        self.runs = RunRepo(self)
        self.files = FileRepo(self)
        self.file_store = FileStore(self)
        self.idem = IdemRepo(self)
        self.tools = ToolExecRepo(self)
        self.snapshots = SnapshotRepo(self)
        self.candidates = CandidateRepo(self)
        self.assumptions = AssumptionRepo(self)
        self.research = ResearchRepo(self)

    # -- 工作区模式 ---------------------------------------------------------
    def _init_mode(self, requested: str | None) -> tuple[str, str]:
        """模式在**建库时**写入，之后只读。

        同一个库不允许用某次请求的参数切到另一种模式：那等于给正式门禁
        开了一个"这次算演练"的旁路。
        """
        from ..enums import WorkspaceMode
        from ..errors import InvalidInput, WorkspaceModeMismatch

        row = self.conn.execute(
            "SELECT value FROM workspace_meta WHERE key='mode'").fetchone()
        if row is None:
            chosen = requested or WorkspaceMode.NORMAL.value
            if chosen not in {m.value for m in WorkspaceMode}:
                raise InvalidInput(f"未知的工作区模式：{chosen}")
            now = _now()
            with self.tx() as c:
                c.execute("INSERT INTO workspace_meta(key,value,updated_at) VALUES(?,?,?)",
                          ("mode", chosen, now))
                c.execute("INSERT INTO workspace_meta(key,value,updated_at) VALUES(?,?,?)",
                          ("mode_origin", "created", now))
            return chosen, "created"

        stored = row["value"]
        if requested is not None and requested != stored:
            raise WorkspaceModeMismatch(
                f"库 {self.path} 已是 {stored} 工作区，不能按本次请求改成 {requested}；"
                "工作区模式只在该库创建时确定")
        origin = self.conn.execute(
            "SELECT value FROM workspace_meta WHERE key='mode_origin'").fetchone()
        return stored, (origin["value"] if origin else "unknown")

    def meta(self, key: str) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM workspace_meta WHERE key=?", (key,)).fetchone()
        return None if row is None else row["value"]

    @property
    def is_drill(self) -> bool:
        return self.mode == "drill"

    # -- 事务 ---------------------------------------------------------------
    @contextmanager
    def tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except Exception:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def table_count(self, table: str) -> int:
        row = self.conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()
        return int(row["n"])


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)

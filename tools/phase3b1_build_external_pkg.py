"""Phase 3B.1 生成外部 RAG 接入**候选变更包**（不应用、不运行外部服务）。

产物（external_changes/）：
- README.md：调用链审计、配置生效表、当前外部文件哈希、隔离/回滚/回归方案；
- patches/001–004：对 AI-Knowledge-Base2 受保护/受控文件的最小差异（unified diff）；
- patches/005-build_finrisk_dev_index.py：**新增文件**（离线建隔离索引，不动共享资产）。

铁律：
- 只读外部项目：全部修改以"原文件内容 + 精确锚点替换 → difflib"生成，
  外部磁盘上的文件一个字节都不动；
- 每个补丁头记录目标文件的当前 sha256——审批者可核对"补丁针对的版本"；
- 本脚本可重复运行（幂等），重新生成会覆盖候选文件本身（外部项目不受影响）。

运行：.venv/Scripts/python.exe tools/phase3b1_build_external_pkg.py
"""
from __future__ import annotations

import difflib
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KB = Path(r"D:\AI-Knowledge-Base2")
PKG = ROOT / "external_changes"
PATCHES = PKG / "patches"


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def make_patch(num: str, target: Path, old_text: str, new_text: str,
               *, note: str) -> None:
    rel = target.relative_to(KB).as_posix()
    diff = difflib.unified_diff(
        old_text.splitlines(keepends=True), new_text.splitlines(keepends=True),
        fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm="\n")
    header = (
        f"# 候选补丁 {num}（未应用、未验证——等待独立审批）\n"
        f"# 目标（外部，冻结/受控）: {target}\n"
        f"# 目标当前 sha256      : {sha256(target)}\n"
        f"# 变更性质             : {note}\n"
        f"# 回滚                 : git apply -R 本文件；或按上方哈希还原\n"
        f"# 应用前必须核对该哈希；不符说明外部文件已演进，本补丁作废需重审\n")
    out = PATCHES / f"{num}.patch"
    # 强制 LF：Windows 默认会写 CRLF，而外部目标文件是 LF——
    # 补丁上下文行尾带 \r 会让 git apply 全部失配。
    with out.open("w", encoding="utf-8", newline="\n") as f:
        f.write(header + "\n" + "".join(diff))
    print(f"  写出 {out.relative_to(ROOT)}")


def main() -> int:
    PATCHES.mkdir(parents=True, exist_ok=True)
    print("== 生成外部候选变更包（只读外部项目）==")

    # ---- 001 models.py：KnowledgeDomain / EvidenceType 增加金融域 ----
    p = KB / "services" / "knowledge_api" / "app" / "models.py"
    old = p.read_text(encoding="utf-8")
    new = old.replace(
        'KnowledgeDomain = Literal["phiheritage", "ningxia_culture", '
        '"ningxia_travel", "mathematical_modeling", "research", '
        '"cement_industry", "medical_vision"]',
        'KnowledgeDomain = Literal["phiheritage", "ningxia_culture", '
        '"ningxia_travel", "mathematical_modeling", "research", '
        '"cement_industry", "medical_vision", "financial_report"]')
    new = new.replace(
        '    "product_document", "industrial_reference", "solution_document", '
        '"case_document",\n]',
        '    "product_document", "industrial_reference", "solution_document", '
        '"case_document",\n    "financial_disclosure",\n]')
    new = new.replace(
        '    "product_document", "industrial_reference", "solution_document", '
        '"case_document",\n})',
        '    "product_document", "industrial_reference", "solution_document", '
        '"case_document",\n    "financial_disclosure",\n})')
    assert new != old and new.count("financial_report") == 1 \
        and new.count("financial_disclosure") == 2, "001 锚点未全部命中"
    make_patch("001-knowledge-domain-financial-report", p, old, new,
               note="枚举扩一名：KnowledgeDomain 加 financial_report；"
                    "EvidenceType Literal 与 legacy 集合加 financial_disclosure。"
                    "不触碰任何现有域的取值与校验顺序")

    # ---- 002 main.py：financial_report 硬元数据过滤分支 + health 报真实索引 ----
    p = KB / "services" / "knowledge_api" / "app" / "main.py"
    old = p.read_text(encoding="utf-8")
    anchor = '    if knowledge_domain == "medical_vision":'
    branch = (
        '    if knowledge_domain == "financial_report":\n'
        '        # 金融域与 modeling/cement 同一信任模型：可信元数据是唯一域标记，\n'
        '        # fail-closed——未声明或声明为其他域的结果一律不放行。\n'
        '        if not isinstance(metadata, dict):\n'
        '            return False\n'
        '        declared = metadata.get("knowledge_domain", metadata.get("domain"))\n'
        '        if declared != "financial_report":\n'
        '            return False\n'
        '        document_type = metadata.get("document_type")\n'
        '        return document_type in set(evidence_types)\n')
    new = old.replace(anchor, branch + anchor, 1)
    assert new != old, "002 过滤分支锚点未命中"
    health_anchor = (
        "    index_available = index_path.is_file()\n"
        "    materials_readable = materials_path.is_dir() and os.access(materials_path, os.R_OK)\n"
        "    healthy = index_available and materials_readable\n")
    health_new = (
        "    index_available = index_path.is_file()\n"
        "    materials_readable = materials_path.is_dir() and os.access(materials_path, os.R_OK)\n"
        "    healthy = index_available and materials_readable\n"
        "    # 健康检查必须能对账真实检索读取的数据：报告检索子进程实际使用的\n"
        "    # 索引路径与其内容哈希（INDEX_FILE 只影响本函数的 index_path 分支，\n"
        "    # 不影响检索；两者不一致时健康结论不得视为检索可用性证明）。\n"
        "    search_index = adapter.effective_index_path()\n"
        "    search_index_sha = None\n"
        "    try:\n"
        "        if search_index.is_file():\n"
        "            import hashlib as _hashlib\n"
        "            search_index_sha = _hashlib.sha256(search_index.read_bytes()).hexdigest()\n"
        "    except OSError:\n"
        "        search_index_sha = None\n")
    new2 = new.replace(health_anchor, health_new, 1)
    assert new2 != new, "002 health 锚点未命中"
    content_anchor = '            "index_available": index_available,\n'
    content_new = ('            "index_available": index_available,\n'
                   '            "search_index": {\n'
                   '                "path": str(search_index),\n'
                   '                "exists": search_index.is_file(),\n'
                   '                "sha256": search_index_sha,\n'
                   '            },\n')
    new2 = new2.replace(content_anchor, content_new, 1)
    assert new2.count("search_index") >= 3, "002 health content 锚点未命中"
    make_patch("002-domain-filter-and-health-index", p, old, new2,
               note="_matches_domain 加 financial_report 硬元数据分支"
                    "（与 modeling 同一信任模型）；/health 增报检索子进程实际"
                    "索引路径与 sha256，用于'健康检查与真实检索同一批数据'对账")

    # ---- 003 evidence_types.yaml：金融域词表 ----
    p = KB / "config" / "evidence_types.yaml"
    old = p.read_text(encoding="utf-8")
    addition = (
        "\n  financial_report:\n"
        "    classification_default: PUBLIC_REFERENCE\n"
        "    # 财报核验只需要披露文件这一类证据；不借用水泥/医疗等域的类别。\n"
        "    evidence_types:\n"
        "      - financial_disclosure\n"
        "    document_type_aliases: {}\n")
    new = old.rstrip("\n") + "\n" + addition
    make_patch("003-evidence-types-financial-report", p, old, new,
               note="注册域词表：financial_report 只声明 financial_disclosure"
                    "一类，不复用其他业务领域的证据类型")

    # ---- 004 knowledge_adapter.py：隔离索引路径传递 + effective_index_path ----
    p = KB / "services" / "knowledge_api" / "app" / "knowledge_adapter.py"
    old = p.read_text(encoding="utf-8")
    init_anchor = (
        "        self.python_executable = python_executable or sys.executable\n"
        "        self.timeout_seconds = 30\n"
        "        self.status_timeout_seconds = 60\n")
    init_new = (
        "        self.python_executable = python_executable or sys.executable\n"
        "        self.timeout_seconds = 30\n"
        "        self.status_timeout_seconds = 60\n"
        "        # 隔离索引：KB_SEARCH_CHUNKS 指向本项目独立生成的索引文件时，\n"
        "        # 检索子进程经 --chunks 读取它（search_docs.py 原生支持该参数，\n"
        "        # 且路径过 runtime_gate），共享 index/chunks.json 不被读写。\n"
        "        # 未设置时行为与现状完全一致。\n"
        "        configured_chunks = os.environ.get(\"KB_SEARCH_CHUNKS\", \"\").strip()\n"
        "        self.chunks_override = Path(configured_chunks) if configured_chunks else None\n"
        "\n"
        "    def effective_index_path(self) -> Path:\n"
        "        \"\"\"Return the index file the governed search subprocess will read.\"\"\"\n"
        "        return self.chunks_override or self.search_script.parent.parent / \"index\" / \"chunks.json\"\n")
    new = old.replace(init_anchor, init_new, 1)
    assert new != old, "004 init 锚点未命中"
    search_anchor = (
        "        if min_score is not None:\n"
        "            command.extend([\"--min-score\", str(min_score)])\n"
        "        return self._run_json(command)\n")
    search_new = (
        "        if min_score is not None:\n"
        "            command.extend([\"--min-score\", str(min_score)])\n"
        "        if self.chunks_override is not None:\n"
        "            command.extend([\"--chunks\", str(self.chunks_override)])\n"
        "        return self._run_json(command)\n"
        "\n")
    new2 = new.replace(search_anchor, search_new, 1)
    assert new2 != new, "004 search 锚点未命中"
    make_patch("004-isolated-index-path", p, old, new2,
               note="KB_SEARCH_CHUNKS → 检索子进程 --chunks（复用脚本既有参数与"
                    "runtime_gate），实现项目级隔离索引；并暴露 effective_index_path()"
                    "供 /health 对账。未设置该 env 时行为逐字节不变")

    # ---- 005 新文件：离线建隔离索引 ----
    new_script = _build_script_text()
    out = PATCHES / "005-build_finrisk_dev_index.py"
    with out.open("w", encoding="utf-8", newline="\n") as f:
        f.write(new_script)
    print(f"  写出 {out.relative_to(ROOT)}（新文件，全文见文件头说明）")

    print("== 候选补丁生成完毕；全部未应用、未验证 ==")
    return 0


def _build_script_text() -> str:
    return '''"""离线为《财报核验与风险线索Agent》公开开发语料生成隔离检索索引。

状态：**候选，未运行，未验证**——本文件属于 external_changes/ 变更包，
须与 001–004 补丁一起经独立审批后才可放入本仓库运行。

设计（为什么不改共享资产）：
- 输入：finrisk 项目的语料清单 + 来源缓存（含实际字节 SHA-256 校验）；
- 输出：**独立索引文件**（--out 指定，默认在知识库仓库之外），不动
  index/chunks.json 等任何共享知识数据；
- 行结构对齐既有 chunks.json schema，每块 metadata 显式声明
  knowledge_domain="financial_report" / document_type="financial_disclosure"，
  使 main.py::_matches_domain 的硬元数据过滤对金融域生效；
- 切分粒度：按页切块（页内过长再按 ~1200 字符续切），保留起始/结束页码，
  使检索结果可回查页码；
- 自校验：写前统计、写后重读计数一致 + 输出文件 sha256 记录到旁车文件；
- 失败行为：任何解析/校验失败即退出非零，**不写输出**（不留半文件）；
- 依赖：PyMuPDF(fitz)（本仓库 kb_admin.py 已使用）；无网络、无模型调用。

用法（审批通过后）：
  python scripts/build_finrisk_dev_index.py \\
      --manifest "D:/Financial Agent/dev/finrisk/docs/corpus_manifest.json" \\
      --cache    "D:/Financial Agent/dev/finrisk/var/sources" \\
      --out      "D:/Financial Agent/dev/finrisk/var/kb-dev-index/chunks.json"
之后以 KB_SEARCH_CHUNKS=<out> 启动 knowledge_api（见 004 补丁），
健康检查 /health 的 search_index.sha256 应与本脚本产物一致。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

CHUNK_TARGET = 1200          # 页内切块目标字符数（与主索引粒度同量级）
FIELD_TEXT = "分片正文"
FIELD_FILE = "原文件名"
FIELD_TITLE = "文档标题"
FIELD_DATE = "文档日期"
FIELD_PAGE_START = "起始页码"
FIELD_PAGE_END = "结束页码"
FIELD_CHUNK_ID = "chunk_id"
FIELD_PREV = "前一个chunk_id"
FIELD_NEXT = "后一个chunk_id"
FIELD_INDEX = "chunk_index"
FIELD_TOTAL = "total_chunks_in_file"


def die(msg: str) -> "NoReturn":            # type: ignore[valid-type]
    print(f"[build_finrisk_dev_index] FATAL: {msg}", file=sys.stderr)
    raise SystemExit(2)


def verify_manifest_and_cache(manifest_path: Path, cache_root: Path) -> list[dict]:
    """复用 finrisk 的清单校验语义：绑定内容版本 + 实际字节完整性。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / ".." /
                           ".." / "Financial Agent" / "dev" / "finrisk" / "src"))
    try:
        from finrisk.corpus import load_manifest
        from finrisk.sources import SourceCache
    except ImportError as exc:
        die(f"无法导入 finrisk 校验模块（需要源缓存与清单同侧校验）：{exc}")
    cache = SourceCache(cache_root)
    return [d.__dict__ for d in load_manifest(manifest_path, cache=cache).documents]


def chunk_pages(doc: dict, pdf_bytes: bytes) -> list[dict]:
    import fitz                                    # PyMuPDF；缺失即失败

    rows: list[dict] = []
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        for page_no in range(len(pdf)):
            text = pdf[page_no].get_text("text").strip()
            if not text:
                continue
            pieces, buf = [], ""
            for para in text.splitlines():
                if len(buf) + len(para) + 1 > CHUNK_TARGET and buf:
                    pieces.append(buf.strip())
                    buf = para
                else:
                    buf = f"{buf}\\n{para}".strip()
            if buf.strip():
                pieces.append(buf.strip())
            for piece in pieces:
                rows.append({
                    "doc": doc, "text": piece,
                    "page_start": page_no + 1, "page_end": page_no + 1,
                    "title": doc.get("title") or doc.get("doc_key") or ""})
    # 跨页合并过短的尾块略——首版按页即可；页码回查优先。
    return rows


def build_rows(docs_with_bytes: list[tuple[dict, bytes]]) -> list[dict]:
    rows: list[dict] = []
    for doc, data in docs_with_bytes:
        sha = hashlib.sha256(data).hexdigest()
        if sha != doc["sha256"]:
            die(f"{doc['doc_key']} 字节校验失败：清单 {doc['sha256'][:12]} "
                f"实际 {sha[:12]}")
        for r in chunk_pages(doc, data):
            rows.append({
                FIELD_CHUNK_ID: f"{doc['source_file'] or doc['doc_key']}_{len(rows):04d}",
                FIELD_FILE: doc.get("source_file") or f"{doc['doc_key']}.pdf",
                FIELD_TITLE: r["title"],
                FIELD_DATE: datetime.now(timezone.utc).isoformat(timespec="seconds"),
                FIELD_TEXT: r["text"],
                "字符数": len(r["text"]),
                "一级标题": r["title"],
                "二级标题": None,
                "所有标题": [r["title"]],
                "章节编号": 0,
                FIELD_PREV: None,          # 邻接链最后统一回填
                FIELD_NEXT: None,
                FIELD_INDEX: 0,
                FIELD_TOTAL: 0,
                FIELD_PAGE_START: r["page_start"],
                FIELD_PAGE_END: r["page_end"],
                "包含重叠": False,
                "重叠字符数": 0,
                "metadata": {"knowledge_domain": "financial_report",
                             "document_type": "financial_disclosure",
                             "provenance": {"url": doc["url"],
                                            "sha256": doc["sha256"],
                                            "doc_key": doc["doc_key"],
                                            "role": doc["role"]}},
            })
    total = len(rows)
    for i, r in enumerate(rows):
        r[FIELD_INDEX] = i
        r[FIELD_TOTAL] = total
        r[FIELD_PREV] = rows[i - 1][FIELD_CHUNK_ID] if i else None
        r[FIELD_NEXT] = rows[i + 1][FIELD_CHUNK_ID] if i + 1 < total else None
    return rows


def atomic_write_json(path: Path, data: list[dict]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    reread = json.loads(path.read_text(encoding="utf-8"))
    if len(reread) != len(data):
        die(f"写后自校验失败：重读 {len(reread)} != 写入 {len(data)}")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_suffix(".sha256").write_text(f"{sha}  {path.name}\\n", encoding="utf-8")
    return sha


def main() -> int:
    ap = argparse.ArgumentParser(description="离线建金融域隔离索引（候选/未验证）")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--cache", required=True)
    ap.add_argument("--out", required=True, help="隔离索引输出路径（仓库外）")
    args = ap.parse_args()

    docs = verify_manifest_and_cache(Path(args.manifest), Path(args.cache))
    cache_root = Path(args.cache)
    from finrisk.sources import SourceCache            # 再取实际字节
    cache = SourceCache(cache_root)
    pairs = []
    for doc in docs:
        record, fv = cache.resolved_record(doc["url"], doc["sha256"])
        if record is None or not fv.ok:
            die(f"{doc['doc_key']} 缓存字节不完整（{fv.status if fv else 'missing'}）")
        pairs.append((doc, cache.file_path(doc["sha256"]).read_bytes()))
    rows = build_rows(pairs)
    if not rows:
        die("没有任何可索引内容；拒绝写空索引")
    sha = atomic_write_json(Path(args.out), rows)
    print(f"[build_finrisk_dev_index] rows={len(rows)} out={args.out} sha256={sha[:16]}…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


if __name__ == "__main__":
    sys.exit(main())

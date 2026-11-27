"""Phase 3B.1 修复后验证探针：四个缺口的修复必须在真实入口生效。

与 docs/phase3b1_gap_probe_before.txt 一一对应；全部在隔离临时目录执行。
任何一项不符合预期都以非零退出——修复被回退时这个探针会失败。

运行：.venv/Scripts/python.exe tools/phase3b1_gap_probe.py --after
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.corpus import (CorpusDocument, CorpusManifest, KnowledgeGatewayClient,
                            load_manifest)
from finrisk.errors import InvalidInput
from finrisk.sources import SourceCache, SourceRecord

PDF = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
URL = "https://static.cninfo.com.cn/finalpage/2026-10-31/1225650048.PDF"
LINES: list[str] = []
FAILED: list[str] = []


def out(s: str = "") -> None:
    print(s)
    LINES.append(s)


def check(code: str, ok: bool, detail: str) -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {code} {detail}")
    LINES.append(f"[{'PASS' if ok else 'FAIL'}] {code} {detail}")
    if not ok:
        FAILED.append(code)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--after", action="store_true")
    args = ap.parse_args()
    out("== Phase 3B.1 修复后验证（隔离临时目录，修复必须真实生效）==")
    tmp = Path(tempfile.mkdtemp(prefix="p3b1-after-"))
    try:
        # ---- [1] 缓存字节完整性：三入口共用一条校验路径 ------------------
        cache = SourceCache(tmp / "sources")
        data = PDF.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        cache._atomic_write_bytes(cache.file_path(sha), data)
        rec = SourceRecord(
            url_key=URL, original_url=URL, download_url=URL, sha256=sha,
            file_size=len(data), fetched_at="probe", verify_status="verified_pdf",
            version=1, title="交通银行2026年第三季度报告", page_count=24)
        cache._save_record(rec)
        fp = cache.file_path(sha)
        tampered = bytearray(data)
        mid = len(data) // 2
        tampered[mid:mid + 16] = b"TAMPEREDTAMPERED"
        fp.write_bytes(bytes(tampered))

        out("")
        out("[1] 文件被同长度替换后：")
        fr = cache.fetch(URL)
        check("1a", fr.cached is False and
              any("回读完整性校验失败" in n for n in fr.record.notes),
              "fetch 回读拒绝坏缓存并留痕（重取不是无痕修复）")
        # 1a 的受控重取已把文件恢复完整——重新篡改，单独测清单入口
        fp.write_bytes(bytes(tampered))
        man = {"corpus_id": "probe", "version": "0", "purpose": "public_dev",
               "documents": [{"doc_key": "ann-x", "url": URL, "sha256": rec.sha256,
                              "role": "target_report"}]}
        (tmp / "m.json").write_text(json.dumps(man, ensure_ascii=False), encoding="utf-8")
        try:
            load_manifest(tmp / "m.json", cache=cache)
            check("1b", False, "load_manifest 竟然通过了损坏缓存")
        except InvalidInput as exc:
            check("1b", "字节完整性" in str(exc), f"load_manifest 拒绝：{str(exc)[:60]}")

        # ---- [2] 客户端按真实契约解析 + 显式映射 -------------------------
        out("")
        out("[2] 真实契约形状的 SearchResponse：")
        real_shape = {
            "query": "净利润", "total_results": 1,
            "results": [{"chunk_id": "601328_2026Q3.pdf_0007", "score": 0.42,
                         "source_file": "601328_2026Q3.pdf",
                         "document_title": "交通银行2026年第三季度报告",
                         "section_title": "二、经营情况",
                         "text": "净利润 74262 万元。不是 60000 万元，"
                                 "例外情形见附注五。" + "补" * 300,
                         "metadata": {"knowledge_domain": "financial_report",
                                      "document_type": "financial_disclosure"}}],
            "retrieval_mode": "persistent_chunk_index", "elapsed_ms": 3,
            "domain_filter": {"requested": "financial_report",
                              "returned_domain": "financial_report"},
            "runtime": {"enforcement": "inactive"}}
        man2 = CorpusManifest(
            corpus_id="probe", version="0.1.0", purpose="public_dev",
            documents=(CorpusDocument(doc_key="ann-x", url=URL, sha256=rec.sha256,
                                      role="target_report",
                                      source_file="601328_2026Q3.pdf"),))
        client = KnowledgeGatewayClient("http://127.0.0.1:1", corpus=man2)
        hits, rejected = client._to_hits("净利润", real_shape)
        full_text = real_shape["results"][0]["text"]
        check("2a", len(hits) == 1 and hits[0].doc_key == "ann-x"
              and hits[0].chunk_id == "601328_2026Q3.pdf_0007",
              f"真实字段名可解析并显式映射到清单 doc_key（hits={len(hits)}）")
        check("2b", hits and hits[0].snippet == full_text,
              f"片段全文保存（{len(hits[0].snippet) if hits else 0}/{len(full_text)} 字）")
        check("2c", hits and len(hits[0].checks) == 2
              and all("映射" in c or "域过滤" in c for c in hits[0].checks),
              "checks 只含实际执行的检查（映射 + 服务端声明的域过滤）")
        check("2d", hits and any("内容哈希" in p for p in hits[0].pending),
              "契约无内容哈希 → 版本未核实如实入 pending")
        unknown = client._to_hits("净利润", {**real_shape, "results": [
            {"chunk_id": "x_1", "score": 0.5, "source_file": "别人的.pdf",
             "text": "t", "metadata": {}}]})
        check("2e", unknown[0] == () and unknown[1][0]["reason"] == "unknown_document",
              "未声明映射的结果不贴清单版本，进 rejected 留诊断")

        # ---- [3] 只读由状态前后对照证明（测试存在且真实检索入口被用） ----
        out("")
        out("[3] 只读证明：")
        import subprocess
        r = subprocess.run(
            [sys.executable, "-m", "pytest",
             "tests/integration/test_corpus_contract.py::"
             "test_search_entry_leaves_business_state_unchanged",
             "--basetemp", str(tmp / "pt-ro"), "-q", "--no-header", "-p", "no:cacheprovider"],
            capture_output=True, text=True, cwd=ROOT)
        check("3a", r.returncode == 0,
              "状态前后对照测试通过（真实客户端入口 × 4 种响应形态，"
              "业务表逐表一致；审计仅 search_query_recorded）")
        src = (ROOT / "src" / "finrisk" / "corpus.py").read_text(encoding="utf-8")
        check("3b", "hits_are_read_only" not in src,
              "空函数已删除，文档不再以它作只读证明")

        # ---- [4] 浏览器取证：执行器已按快照身份定位 ----------------------
        out("")
        out("[4] 浏览器取证：")
        bsrc = (ROOT / "tools" / "phase3a_browser_check.py").read_text(encoding="utf-8")
        check("4a", "found = sorted" not in bsrc          # 旧的"按 mtime 挑文件"取证已删
              and "report_rows" in bsrc and "decoy" in bsrc
              and "N-fail" in bsrc,
              "按 mtime 挑产物的取证已移除；改为页面受控产物引用 + 快照身份"
              " + 诱饵反例 + 导出失败反例（现存 mtime 仅用于证明诱饵干扰被忽略）")
        r2 = subprocess.run(
            [sys.executable, "tools/phase3a_browser_check.py"],
            capture_output=True, text=True, cwd=ROOT)
        tail = (r2.stdout.strip().splitlines() or [""])[-1]
        check("4b", r2.returncode == 0 and "26/26" in tail,
              f"执行器完整跑通（{tail}）")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    _main_code = main()
    code = _main_code if not FAILED else 1
    (ROOT / "docs" / "phase3b1_gap_probe_after.txt").write_text(
        "\n".join(LINES) + "\n", encoding="utf-8")
    raise SystemExit(code)

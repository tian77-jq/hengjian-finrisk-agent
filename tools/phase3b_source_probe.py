"""Phase 3B 探针：真实公网来源 → 缓存 → 与本地样例字节比对。

只证明"已知 URL 的受控下载能力 + 这份文件与本地样例字节一致"，
**不**证明 T1 自动公告检索完成，也不证明财务内容相同之外的任何事。
原始输出落到 `docs/phase3b_source_probe.txt`，留作验收证据。
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.sources import SourceCache          # noqa: E402

URL = "https://static.cninfo.com.cn/finalpage/2026-10-31/1225650048.PDF"
LOCAL = Path(r"D:\Financial Agent\ECV2026-财报核验风险线索Agent\data\601328_2026Q3.pdf")
OUT = ROOT / "docs" / "phase3b_source_probe.txt"

META = {
    "publisher": "上海证券交易所（巨潮资讯网镜像）",
    "title": "交通银行2026年第三季度报告",
    "announcement_id": "1225650048",
    "disclosure_date": "2026-10-31",
    "subject": "交通银行",
    "period": "2026Q3",
}


def main() -> int:
    lines: list[str] = []

    def say(msg: str) -> None:
        print(msg)
        lines.append(msg)

    say(f"# Phase 3B 来源探针（真实网络） {OUT.name}")
    say(f"# 时间：{__import__('datetime').datetime.now().isoformat(timespec='seconds')}")
    say(f"# 目标 URL：{URL}")
    say(f"# 本地样例：{LOCAL}")
    say("")

    cache = SourceCache(ROOT / "var" / "sources")
    result = cache.fetch(URL, metadata=META, force=True)
    r = result.record
    say(f"verify_status = {r.verify_status}")
    say(f"file_size     = {r.file_size}")
    say(f"page_count    = {r.page_count}")
    say(f"version       = {r.version}（force 重取；previous={r.previous_sha256}）")
    say(f"sha256(cached)= {r.sha256}")
    say(f"download_url  = {r.download_url}")
    say(f"notes         = {list(r.notes)}")
    say("")

    local = LOCAL.read_bytes()
    local_sha = hashlib.sha256(local).hexdigest()
    say(f"sha256(local) = {local_sha}")
    identical = local == result.file_path.read_bytes()
    say(f"byte-identical = {identical}")
    if not identical:
        say("→ 字节不一致：保留双方文件与差异状态，**不**声称财务内容相同。")
    else:
        say("→ 本地样例与公开公告字节完全一致（同一文件的证据）。")
    say("")
    say("范围声明：本次成功只证明'已知公告 URL → 受控下载 → 内容验证 → 字节比对'"
        "这一段取数能力；T1 自动公告检索仍未实现。")

    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if (r.verified and identical) else 1


if __name__ == "__main__":
    raise SystemExit(main())

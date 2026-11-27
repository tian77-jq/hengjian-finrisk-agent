"""`python -m finrisk.web --db var/workbench.db --sample <pdf>`"""
from __future__ import annotations

import argparse
from pathlib import Path

from .server import Sample, Workbench, serve


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="finrisk.web", description="本地 T6 工作台")
    p.add_argument("--db", default="var/workbench.db", help="SQLite 库路径")
    p.add_argument("--out", default="var/reports", help="报告输出目录")
    p.add_argument("--host", default="127.0.0.1", help="只能绑回环地址")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--mode", choices=("normal", "drill"), default=None,
                   help="仅建库时生效；已存在的库以库内登记为准")
    p.add_argument("--sample", action="append", default=[],
                   metavar="PDF", help="可导入的样例（可多次给出）")
    p.add_argument("--period", default="2026-01-01:2026-09-30",
                   help="样例的报告期 start:end")
    p.add_argument("--label", default="", help="样例显示名")
    p.add_argument("--reviewer", default="local-user", help="审计标签（非身份认证）")
    p.add_argument("--sources", default="var/sources",
                   help="N2 来源缓存目录（只读展示；空字符串关闭）")
    p.add_argument("--corpus-manifest", default="docs/corpus_manifest.json",
                   help="语料清单路径（只读展示；空字符串关闭）")
    p.add_argument("--open", action="store_true", help="启动后打开浏览器")
    args = p.parse_args(argv)

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        p.error("只能监听回环地址；本阶段不做公网发布")

    start, _, end = args.period.partition(":")
    samples = tuple(Sample(path=Path(s), start=start, end=end or start,
                           label=args.label) for s in args.sample)
    app = Workbench(db=Path(args.db), out_dir=Path(args.out), samples=samples,
                    allow_files=tuple(Path(s) for s in args.sample),
                    requested_mode=args.mode, reviewer=args.reviewer,
                    host=args.host, port=args.port,
                    sources_dir=(Path(args.sources) if args.sources else None),
                    corpus_manifest=(Path(args.corpus_manifest)
                                     if args.corpus_manifest else None))
    return serve(app, open_browser=args.open)


if __name__ == "__main__":
    raise SystemExit(main())

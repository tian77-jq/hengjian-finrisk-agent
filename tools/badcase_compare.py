"""bad case 对照：真的去跑登记的回归测试，然后出对照表。

用法
----
    python tools/badcase_compare.py                 # 跑全部并打印 Markdown 表
    python tools/badcase_compare.py --json out.json # 另外落一份机器可读结果

为什么不是"读一张表"
--------------------
《Agent 开发经》过失第 4 组：曾经成功冒充当前健康。如果对照只是把 JSON 里的
`status: fixed` 打出来，那它永远显示"已修复"。这里用 pytest 实跑登记的 nodeid，
失败会体现在回填列里。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finrisk.capability import badcases  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="bad case 回归对照")
    ap.add_argument("--library", default=str(ROOT / "badcases" / "badcases.json"))
    ap.add_argument("--json", default=None, help="把结果写到这个路径")
    ap.add_argument("--no-run", action="store_true", help="只校验条目，不跑 pytest")
    args = ap.parse_args(argv)

    cases = badcases.load(args.library)
    check = badcases.validate_all(cases)
    print(f"条目 {check['total']} 条 | 按层 {check['by_layer']} | 按状态 {check['by_status']}")
    if not check["ok"]:
        print(f"台账自身有问题：重复={check['duplicates']} "
              f"声称已修但无回归={check['fixed_without_regression']}")
        return 2

    results = None
    if not args.no_run:
        print("正在跑登记的回归测试……")
        results = badcases.run_regressions(cases, root=ROOT)
        print(f"pytest exit={results.get('exit_code')} | {results.get('tail')}")

    print()
    print(badcases.to_markdown(cases, results))

    if args.json:
        payload = {"validation": check, "regressions": results,
                   "cases": [c.as_dict() for c in cases]}
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n已写入 {args.json}")

    return 0 if (results is None or results.get("ok")) else 1


if __name__ == "__main__":
    raise SystemExit(main())

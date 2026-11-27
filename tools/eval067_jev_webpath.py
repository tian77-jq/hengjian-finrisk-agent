"""EVAL-067：验证网页对话里真实走 Jev 意图判断路径（_business_hint）。

不改正在跑的 8768 服务（避免破坏其进程内 DeepSeek 配置），而是在独立进程
用同一份产品代码（Workbench + ChatService._business_hint）复现网页调用路径，
证明「打通出口 + 凭据 + 配置」后，网页那条 Jev 判断逻辑真实可用。

仅做意图判断（Jev 是路由提示，不是答案生成），不产生正式业务状态。
"""
from __future__ import annotations

import json
import argparse
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from finrisk.web.chat_service import ChatService
from finrisk.web.server import Workbench


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--live', action='store_true')
    ap.add_argument('--db', default='var/eval067/webpath-diagnostic.db')
    ap.add_argument('--out', default=f'var/eval067/jev-webpath-{uuid.uuid4().hex[:12]}.json')
    args = ap.parse_args()
    if not args.live:
        print(json.dumps({'verdict':'readonly', 'dispatch_attempts':0,
                          'note':'未传 --live，未发起模型调用'}, ensure_ascii=False))
        return 0
    out = Path(args.out)
    app = Workbench(db=Path(args.db), out_dir=Path(args.db).parent / 'out',
                    requested_mode="normal", port=0)
    service = ChatService(app)  # invoke=None → 真实 Jev 路径
    cases = [
        "帮我核对这份财报的净利润和上年同期对不对得上，有没有异常",
        "理财产品的风险等级和费率怎么看，我是C1保守型",
        "两期数据能对上吗？帮我整理投研资料",
        "今天天气不错",
    ]
    results = []
    for text in cases:
        hint = service._business_hint("EVAL067-WEBPATH", text, "")
        results.append({
            "utterance": text,
            "status": hint.get("status"),
            "line": hint.get("line"),
            "http_status": (hint.get("receipt") or {}).get("http_status"),
            "test_double": (hint.get("receipt") or {}).get("test_double"),
            "model_identity": (hint.get("receipt") or {}).get("model_identity"),
            "decision_reason": hint.get("decision_reason"),
            "answer": hint.get("answer"),
        })
    verdict = "webpath_jev_ok" if all(
        r["status"] == "ok" and r["test_double"] is False
        and r["http_status"] == 200 for r in results) else "webpath_jev_incomplete"
    payload = {
        "contract": "jev-webpath-v1", "eval": "EVAL-067",
        "verdict": verdict,
        "note": "Jev 只给路由提示；失败降级 line=unknown 不是判断错误；本路径不改正式业务状态",
        "results": results,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if verdict == 'webpath_jev_ok' else 1


if __name__ == "__main__":
    raise SystemExit(main())

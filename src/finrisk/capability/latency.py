"""响应速度基线：本机回环打点，输出 P50/P90/P95/P99。

为什么不能只报平均值
--------------------
平均值会把"大部分很快、少数卡死"抹平，而用户感受到的正是那些卡死的。这里保存
全部样本，按最近秩法算分位（样本 < 20 时分位数没有统计意义，`reliable=False`）。

边界
----
- 本机回环，不含网络时延、不含真实模型推理时延；
- `model_mode=off` 下测的是"本地确定性路径"，不是"AI 回答速度"；
- 不等于线上 SLO，不得写成 SLA。
"""
from __future__ import annotations

import json
import math
import statistics
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

CONTRACT = "latency-baseline-v1"
MIN_RELIABLE_SAMPLES = 20


def percentile(samples: list[float], p: float) -> float | None:
    """最近秩法（nearest-rank）：index = ceil(p/100 * N)，不插值。

    样本少时插值会造出不存在的精度；最近秩只会返回真实观测到的值。
    """
    if not samples:
        return None
    ordered = sorted(samples)
    k = math.ceil(p / 100 * len(ordered))
    k = max(1, min(len(ordered), k))
    return round(ordered[k - 1], 2)


@dataclass
class LatencyRecorder:
    label: str
    samples: list[float] = field(default_factory=list)
    errors: int = 0

    def add(self, ms: float) -> None:
        self.samples.append(ms)

    def summary(self) -> dict:
        s = self.samples
        return {
            "contract": CONTRACT, "label": self.label, "n": len(s),
            "errors": self.errors,
            "reliable": len(s) >= MIN_RELIABLE_SAMPLES,
            "min": round(min(s), 2) if s else None,
            "mean": round(statistics.fmean(s), 2) if s else None,
            "p50": percentile(s, 50), "p90": percentile(s, 90),
            "p95": percentile(s, 95), "p99": percentile(s, 99),
            "max": round(max(s), 2) if s else None,
        }


def measure_callable(fn, *, n: int = 30, label: str = "callable") -> dict:
    rec = LatencyRecorder(label)
    for _ in range(n):
        t0 = time.perf_counter()
        try:
            fn()
        except Exception:                     # noqa: BLE001 - 延迟测量要记录失败次数
            rec.errors += 1
        rec.add((time.perf_counter() - t0) * 1000)
    return rec.summary()


def _direct_opener():
    """显式空代理：环境里的 HTTP_PROXY 会把 127.0.0.1 也劫持到代理，导致 502。

    回环请求本来就不该经过代理；这里不读环境变量，也不允许调用方覆盖成代理，
    否则测出来的"延迟"是代理的延迟，不是产品的。
    """
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def probe_http(url: str, *, n: int = 30, headers: dict | None = None,
               timeout: float = 10.0, label: str | None = None) -> dict:
    """真实打点：每个请求独立连接，不复用 keep-alive（逼近冷请求）。"""
    rec = LatencyRecorder(label or url)
    opener = _direct_opener()
    statuses: dict[str, int] = {}
    for _ in range(n):
        req = urllib.request.Request(url, headers={**(headers or {}),
                                                  "Connection": "close"})
        t0 = time.perf_counter()
        try:
            with opener.open(req, timeout=timeout) as resp:
                resp.read()
                statuses[str(resp.status)] = statuses.get(str(resp.status), 0) + 1
        except urllib.error.HTTPError as exc:
            statuses[str(exc.code)] = statuses.get(str(exc.code), 0) + 1
            rec.errors += 1
        except Exception:                     # noqa: BLE001
            statuses["error"] = statuses.get("error", 0) + 1
            rec.errors += 1
        rec.add((time.perf_counter() - t0) * 1000)
    out = rec.summary()
    out["statuses"] = statuses
    out["url"] = url
    out["proxy_bypassed"] = True
    out["boundary"] = "本机回环，不含模型推理时延；非线上 SLO"
    return out


def compare(baseline: dict, current: dict, *, tolerance: float = 1.2) -> dict:
    """与基线比：P95 超出容忍倍数就报回归。没有基线时不假装通过。"""
    b, c = baseline.get("p95"), current.get("p95")
    if b is None or c is None:
        return {"ok": None, "reason": "缺 P95，无法比较"}
    ratio = round(c / b, 3) if b else None
    return {"ok": bool(ratio is not None and ratio <= tolerance),
            "baseline_p95": b, "current_p95": c, "ratio": ratio,
            "tolerance": tolerance,
            "reason": "在容忍范围内" if (ratio or 0) <= tolerance else "P95 回归"}


def write_baseline(path: str | Path, payload: dict) -> str:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(target)

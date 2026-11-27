"""短时长稳定性循环（soak）：只报跑过的那段，不假装 7×24。

能证明什么
----------
在 T 秒内重复打同一入口 N 次：错误率、延迟是否随轮次漂移、Python 层内存是否
单调增长、traceback 是否出现。这些是"长跑会不会崩"的**下界证据**。

不能证明什么
------------
- 没跑 7×24，就不能写"长期不中断"；
- 本机回环，不覆盖真实网络抖动、不覆盖模型侧限流；
- `tracemalloc` 只看 Python 堆，看不到 SQLite 页缓存与操作系统缓存增长。
"""
from __future__ import annotations

import gc
import time
import tracemalloc
from dataclasses import dataclass, field

CONTRACT = "soak-v1"


@dataclass
class SoakResult:
    label: str
    duration_s: float
    iterations: int = 0
    errors: int = 0
    error_samples: list[str] = field(default_factory=list)
    latencies_ms: list[float] = field(default_factory=list)
    mem_start_kb: float = 0.0
    mem_end_kb: float = 0.0
    mem_peak_kb: float = 0.0

    def summary(self) -> dict:
        lat = sorted(self.latencies_ms)
        def pct(p: float) -> float | None:
            if not lat:
                return None
            k = max(1, min(len(lat), int(round(p / 100 * len(lat) + 0.5))))
            return round(lat[k - 1], 2)

        first_half = self.latencies_ms[:len(self.latencies_ms) // 2] or [0]
        second_half = self.latencies_ms[len(self.latencies_ms) // 2:] or [0]
        drift = (sum(second_half) / len(second_half)) / (sum(first_half) / len(first_half) or 1)
        return {
            "contract": CONTRACT, "label": self.label,
            "duration_s": round(self.duration_s, 2),
            "iterations": self.iterations,
            "errors": self.errors,
            "error_rate": round(self.errors / self.iterations, 6) if self.iterations else None,
            "error_samples": self.error_samples[:5],
            "p50_ms": pct(50), "p95_ms": pct(95), "max_ms": pct(100),
            "latency_drift_ratio": round(drift, 3),
            "mem_start_kb": round(self.mem_start_kb, 1),
            "mem_end_kb": round(self.mem_end_kb, 1),
            "mem_peak_kb": round(self.mem_peak_kb, 1),
            "mem_growth_kb": round(self.mem_end_kb - self.mem_start_kb, 1),
            "boundary": ("只覆盖本次跑过的时长与入口；未做 7×24；"
                         "tracemalloc 仅 Python 堆；本机回环不含真实网络"),
        }


def run(fn, *, duration_s: float = 30.0, min_iterations: int = 10,
        label: str = "soak", max_iterations: int | None = None) -> dict:
    """以 `fn()` 为一次迭代，跑到时长用尽（至少 `min_iterations` 次）。"""
    result = SoakResult(label=label, duration_s=duration_s)
    gc.collect()
    tracemalloc.start()
    result.mem_start_kb = tracemalloc.get_traced_memory()[0] / 1024
    started = time.perf_counter()
    try:
        while True:
            elapsed = time.perf_counter() - started
            if elapsed >= duration_s and result.iterations >= min_iterations:
                break
            if max_iterations is not None and result.iterations >= max_iterations:
                break
            t0 = time.perf_counter()
            try:
                fn()
            except Exception as exc:          # noqa: BLE001 - 循环必须继续，错误要计数
                result.errors += 1
                if len(result.error_samples) < 5:
                    result.error_samples.append(f"{type(exc).__name__}: {exc}"[:200])
            result.latencies_ms.append((time.perf_counter() - t0) * 1000)
            result.iterations += 1
        current, peak = tracemalloc.get_traced_memory()
        result.mem_end_kb = current / 1024
        result.mem_peak_kb = peak / 1024
    finally:
        tracemalloc.stop()
        result.duration_s = time.perf_counter() - started
    return result.summary()

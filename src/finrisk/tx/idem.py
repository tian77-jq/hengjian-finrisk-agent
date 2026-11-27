"""幂等：key 表示"同一次逻辑请求"，payload_hash 表示"这次请求的内容"。

- 同 key 同 payload → 返回已记录结果；
- 同 key 不同 payload → IdempotencyConflict；
- 作用域含 task_id，因此**不同任务不会因内容相同被全局合并**。
"""
from __future__ import annotations

from hashlib import sha256

from ..errors import IdempotencyConflict
from ..store.db import dumps


def payload_hash(payload) -> str:
    return sha256(dumps(payload).encode("utf-8")).hexdigest()


def check(store, task_id: str, operation: str, key: str, phash: str) -> str | None:
    hit = store.idem.lookup(task_id, operation, key)
    if hit is None:
        return None
    stored_hash, result_ref = hit
    if stored_hash != phash:
        raise IdempotencyConflict(
            f"同一幂等键 {key} 对应不同内容：已记录 {stored_hash[:8]}，本次 {phash[:8]}")
    return result_ref


def record(store, task_id: str, operation: str, key: str, phash: str,
           result_ref: str) -> None:
    store.idem.put(task_id, operation, key, phash, result_ref)

"""EVAL-048 变异反证（品牌面）：撤销口号改动，确认产品面用例必须变红。

反证两个独立缺陷：
  M1 主标语退回方法论三句  —— 模拟"口号又退回讲机制"
  M2 主张块层级被破坏      —— 模拟"claim-lead 丢失，收益句不再在证据之上"

用法：
  python tools/countercheck_eval048_brand.py mutate M1   # 备份 + 注入
  python tools/countercheck_eval048_brand.py restore     # 按字节还原并核对 SHA256

还原是逐字节写回原始快照，不做字符串反向替换——反向替换会在
"变异本身就改到了锚点"时静默还原成另一个文件。
"""
from __future__ import annotations

import hashlib
import pathlib
import sys

TARGET = pathlib.Path("src/finrisk/web/static/index.html")
BACKUP = pathlib.Path("var/eval048-index.before")

SLOGAN = "数字有来路，结论有边界。"
OLD = "数字有源 · 结论有界 · 复核有痕"

MUTATIONS = {
    "M1": (SLOGAN, OLD),
    "M2": ('class="claim-lead"', 'class="claim-lead-legacy"'),
}


def sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def mutate(name: str) -> int:
    if name not in MUTATIONS:
        print(f"未知变异 {name}；可选 {sorted(MUTATIONS)}")
        return 2
    original = TARGET.read_bytes()
    if not BACKUP.exists():
        BACKUP.write_bytes(original)
    print("sha256_before=" + sha(original))
    blob = original.decode("utf-8")
    old, new = MUTATIONS[name]
    hits = blob.count(old)
    if hits != 1:
        print(f"anchor_count={hits} 期望 1，拒绝变异")
        return 2
    mutated = blob.replace(old, new, 1).encode("utf-8")
    if mutated == original:
        print("变异未生效")
        return 2
    TARGET.write_bytes(mutated)
    print("mutated=" + name)
    print("sha256_mutated=" + sha(mutated))
    return 0


def restore() -> int:
    if not BACKUP.exists():
        print("缺少备份，拒绝还原")
        return 2
    original = BACKUP.read_bytes()
    TARGET.write_bytes(original)
    after = TARGET.read_bytes()
    print("sha256_restored=" + sha(after))
    print("byte_identical=" + str(after == original).lower())
    residue = after.decode("utf-8").count("claim-lead-legacy") + after.decode("utf-8").count(OLD)
    print("MUTATED_residue=" + str(residue))
    return 0 if after == original and residue == 0 else 1


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "mutate":
        name = sys.argv[2] if len(sys.argv) > 2 else "M1"
        raise SystemExit(mutate(name))
    raise SystemExit(restore())

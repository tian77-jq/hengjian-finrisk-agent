"""EVAL-048 变异反证：撤销全角/半角归一化，确认回归用例必须变红。

用法：
  python tools/countercheck_eval048.py mutate     # 备份 + 注入变异
  python tools/countercheck_eval048.py restore    # 按字节还原并核对 SHA256
"""
from __future__ import annotations

import hashlib
import pathlib
import sys

TARGET = pathlib.Path("src/finrisk/explainprompt.py")
BACKUP = pathlib.Path("var/eval048-explainprompt.before")

FULL = "[A-Za-z0-9_().+*/^\\- \\t（）＋－＊／×÷]+"
HALF = "[A-Za-z0-9_().+*/^\\- \\t]+"


def sha(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def mutate() -> int:
    original = TARGET.read_bytes()
    BACKUP.write_bytes(original)
    print("sha256_before=" + sha(TARGET))
    blob = original.decode("utf-8")
    if blob.count(FULL) != 1:
        print(f"anchor_count={blob.count(FULL)} 期望 1，拒绝变异")
        return 2
    mutated = blob.replace(FULL, HALF, 1).encode("utf-8")
    if mutated == original:
        print("变异未生效")
        return 2
    TARGET.write_bytes(mutated)
    print("sha256_mutated=" + sha(TARGET))
    print("MUTATED=1")
    return 0


def restore() -> int:
    if not BACKUP.exists():
        print("缺少备份，拒绝还原")
        return 2
    original = BACKUP.read_bytes()
    TARGET.write_bytes(original)
    after = hashlib.sha256(TARGET.read_bytes()).hexdigest()
    before = hashlib.sha256(original).hexdigest()
    residue = TARGET.read_text(encoding="utf-8").count("MUTATED")
    print("sha256_restored=" + after)
    print("byte_identical=" + str(after == before).lower())
    print("MUTATED_residue=" + str(residue))
    return 0 if after == before else 1


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    raise SystemExit(mutate() if action == "mutate" else restore())

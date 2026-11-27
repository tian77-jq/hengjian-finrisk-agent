"""EVAL-049 变异反证：撤销场景化与信任页的约束，确认用例必须变红。

六组变异各自打一条独立主张：

  M1 场景问句退回长句        —— 208px 侧栏会断在词中间（"说法站/不住"读成反义）
  M2 入口名退回功能名        —— 同一能力在页面与业务规则表出现两个名字
  M3 入口卡露出任务代码      —— 界面重新出现 risk_review 这种内部标识
  M4 未开放项塞一个死链      —— 点了 404，比明确说"未开放"更伤人
  M5 信任页混入营销话术      —— "已通过验收""行业领先"是没发生过的事
  M6 限制条数虚报            —— 声明 12 条但表里只有 11 行

用法：
  python tools/countercheck_eval049.py mutate M1
  python tools/countercheck_eval049.py restore

还原是逐字节写回原始快照，不做字符串反向替换——反向替换会在
"变异本身改到了锚点"时静默还原成另一个文件。
"""
from __future__ import annotations

import hashlib
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent

TARGETS = {
    "api": ROOT / "src/finrisk/api.py",
    "appjs": ROOT / "src/finrisk/web/static/app.js",
    "trust": ROOT / "src/finrisk/web/static/trust.html",
}
BACKUP_DIR = ROOT / "var"

MUTATIONS = {
    "M1": ("api",
           '"question": "产品材料站得住吗？",',
           '"question": "给客户的产品材料，说法站不站得住？",'),
    "M2": ("api",
           '{"code": "risk_review", "name": "财报核验",',
           '{"code": "risk_review", "name": "风险核验",'),
    "M3": ("appjs",
           '<div class="tt-scene">${esc(t.question)}</div>',
           '<div class="tt-scene">${esc(t.question)}（${esc(t.code)}）</div>'),
    "M4": ("api",
           '"entry": None, "available": False,',
           '"entry": "/soon", "available": False,'),
    "M5": ("trust",
           "<h2>三、已知做不到的（11 条）</h2>",
           "<p>本产品已通过验收，属行业领先方案。</p>\n"
           "    <h2>三、已知做不到的（11 条）</h2>"),
    "M6": ("trust", "共 11 条", "共 12 条"),
}


def sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def backup_path(key: str) -> pathlib.Path:
    return BACKUP_DIR / f"eval049-{key}.before"


def mutate(name: str) -> int:
    if name not in MUTATIONS:
        print(f"未知变异 {name}；可选 {sorted(MUTATIONS)}")
        return 2
    key, old, new = MUTATIONS[name]
    target = TARGETS[key]
    original = target.read_bytes()

    # 首次变异时留存基线快照；后续变异沿用同一份，保证 restore 回到最初字节
    backup = backup_path(key)
    if not backup.exists():
        backup.write_bytes(original)

    text = original.decode("utf-8")
    hits = text.count(old)
    if hits != 1:
        print(f"anchor_count={hits} 期望 1，拒绝变异（{key}）")
        return 2
    mutated = text.replace(old, new, 1).encode("utf-8")
    if mutated == original:
        print("变异未生效")
        return 2

    print(f"target={target.relative_to(ROOT)}")
    print("sha256_before=" + sha(original))
    target.write_bytes(mutated)
    print("mutated=" + name)
    print("sha256_mutated=" + sha(mutated))
    return 0


def restore() -> int:
    ok = True
    for key, target in TARGETS.items():
        backup = backup_path(key)
        if not backup.exists():
            print(f"{key}: 无备份，跳过")
            continue
        original = backup.read_bytes()
        target.write_bytes(original)
        after = target.read_bytes()
        same = after == original
        print(f"{key}: sha256_restored={sha(after)} byte_identical={str(same).lower()}")
        if not same:
            ok = False

    residue = 0
    for key, target in TARGETS.items():
        text = target.read_bytes().decode("utf-8")
        residue += text.count("风险核验") + text.count("已通过验收")
        residue += text.count("（${esc(t.code)}）") + text.count('"/soon"')
        residue += text.count("共 12 条") + text.count("给客户的产品材料，说法站不站得住？")
    print("MUTATED_residue=" + str(residue))
    return 0 if ok and residue == 0 else 1


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "mutate":
        raise SystemExit(mutate(sys.argv[2] if len(sys.argv) > 2 else "M1"))
    raise SystemExit(restore())

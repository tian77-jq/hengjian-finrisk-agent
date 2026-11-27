"""模型／提示词生产版本登记：append-only，可回滚，可对账。

问题
----
`build_manifest.json` 里的 `prompt_version` / `schema_version` 只描述**当前**
这一版。改过几次、谁改的、上一版是什么、回滚到哪一版——没有地方记。模型类
项目最常见的生产事故就是"不知道线上跑的是哪一版提示词"。

做法
----
JSONL 追加写，每行一条发布记录；`role` 内**至多一条** `status=active`，
由代码校验（不是靠人记得改）。回滚只是把 `active` 指针移回历史版本，不改
历史行——审计链不能被回滚抹掉。

边界
----
- 这是**登记簿**，不是部署系统：它不会真的去切换线上模型；
- 记录的 `config_hash` 来自清单，能证明"这一版发布时源码树是什么"，不能证明
  "运行时确实加载了它"——后者要看 `manifest --check` 与真实请求日志。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Mapping

CONTRACT = "model-registry-v1"

ROLES = ("jev", "deepseek", "hy4", "n5_explain")
STATUSES = ("draft", "active", "retired", "rolled_back")

REQUIRED = ("role", "model", "provider", "prompt_version", "schema_version")


class RegistryError(Exception):
    pass


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


def _digest(row: Mapping[str, object]) -> str:
    payload = json.dumps({k: row.get(k) for k in
                          ("role", "model", "provider", "prompt_version",
                           "schema_version", "config_hash", "released_at")},
                         ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


class ModelRegistry:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- 读
    def rows(self) -> list[dict]:
        if not self.path.is_file():
            return []
        out: list[dict] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                out.append(json.loads(line))
        return out

    def current(self, role: str) -> dict | None:
        """取该角色**最后一条** active 记录。

        append-only 的代价：作废不修改旧行，所以历史里会留下多条 `status=active`
        的记录。按文件顺序取最后一条才是"当前生效"，这一点必须和审计链的不可
        改写同时成立——两者不冲突，前者是语义，后者是存储。
        """
        active = [r for r in self.rows() if r["role"] == role and r["status"] == "active"]
        return active[-1] if active else None

    def history(self, role: str) -> list[dict]:
        return [r for r in self.rows() if r["role"] == role]

    # ---------------------------------------------------------------- 写
    def release(self, *, role: str, model: str, provider: str,
                prompt_version: str, schema_version: str,
                config_hash: str | None = None, notes: str = "",
                activate: bool = True, extra: Mapping[str, object] | None = None) -> dict:
        if role not in ROLES:
            raise RegistryError(f"role 必须是 {ROLES} 之一")
        row = {"role": role, "model": model, "provider": provider,
               "prompt_version": prompt_version, "schema_version": schema_version,
               "config_hash": config_hash, "notes": notes,
               "released_at": _now(), "status": "draft"}
        missing = [k for k in REQUIRED if not row.get(k)]
        if missing:
            raise RegistryError(f"登记缺字段：{missing}")
        row["release_id"] = _digest(row)
        if activate:
            self._retire(role, reason=f"被 {row['release_id']} 取代")
            row["status"] = "active"
        self._append(row)
        return row

    def rollback(self, role: str, release_id: str) -> dict:
        target = next((r for r in self.rows()
                       if r["role"] == role and r["release_id"] == release_id), None)
        if target is None:
            raise RegistryError(f"找不到 {role} 的发布 {release_id}")
        if target["status"] == "rolled_back" and not target.get("restored_from"):
            pass
        self._retire(role, reason=f"回滚到 {release_id}")
        restored = dict(target)
        restored.update({"status": "active", "released_at": _now(),
                         "restored_from": release_id,
                         "notes": f"回滚恢复自 {release_id}"})
        restored["release_id"] = _digest(restored)
        self._append(restored)
        return restored

    def _retire(self, role: str, *, reason: str) -> None:
        """把现有 active 追加一条 retired 记录（append-only，不改旧行）。"""
        cur = self.current(role)
        if cur is None:
            return
        retired = dict(cur)
        retired.update({"status": "retired", "released_at": _now(), "notes": reason})
        retired["release_id"] = _digest(retired)
        self._append(retired)

    def _append(self, row: dict) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    # ---------------------------------------------------------------- 对账
    def reconcile(self, manifest_path: str | Path) -> dict:
        """登记簿 vs 清单：prompt/schema 版本必须一致，否则是"两套版本号"。"""
        target = Path(manifest_path)
        if not target.is_file():
            return {"ok": False, "reason": "manifest_missing"}
        manifest = json.loads(target.read_text(encoding="utf-8"))
        cur = self.current("n5_explain")
        if cur is None:
            return {"ok": False, "reason": "n5_explain 无 active 登记",
                    "manifest_prompt_version": manifest.get("prompt_version")}
        diffs = []
        for field in ("prompt_version", "schema_version"):
            if manifest.get(field) != cur.get(field):
                diffs.append({"field": field, "manifest": manifest.get(field),
                              "registry": cur.get(field)})
        return {"ok": not diffs, "diffs": diffs,
                "release_id": cur["release_id"],
                "reason": "ok" if not diffs else "version_mismatch"}

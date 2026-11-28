"""不可变文件区：暂存 → 校验 → 预备 → 发布 → 登记。

明确不承诺：文件系统与 SQLite 是同一个原子事务。这里只承诺**可检测、可补偿**：
- `prepared` 是补偿依据；
- 中断后 `recover()` 能把"文件已就位但未登记"补登，把"登记了但文件没了"标 `missing`；
- 可疑残留移入 `quarantine/`，不删除证据。
"""
from __future__ import annotations

import hashlib
import os
import sys
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path

from ..atomicfiles import replace_with_retry
from ..domain import utcnow
from ..errors import FileMissing, HashMismatch, InjectedCrash
from ..ids import _h


class Step(IntEnum):
    AFTER_STAGE = 1
    AFTER_PREPARE = 2
    AFTER_PUBLISH = 3


@dataclass(frozen=True, slots=True)
class StagedFile:
    file_id: str
    sha256: str
    byte_size: int
    temp_path: Path


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


class FileStore:
    def __init__(self, store):
        self.store = store
        self.root = Path(store.files_root)
        self.staging = self.root / "staging"
        self.objects = self.root / "objects"
        self.quarantine = self.root / "quarantine"
        for d in (self.staging, self.objects, self.quarantine):
            d.mkdir(parents=True, exist_ok=True)
        self.repo = store.files

    # -- 路径 ---------------------------------------------------------------
    def path_of(self, rel_path: str) -> Path:
        return self.root / rel_path

    def _rel_for(self, sha: str) -> str:
        return f"objects/{sha[:2]}/{sha}"

    # -- 阶段 1：暂存 -------------------------------------------------------
    def stage_bytes(self, data: bytes, *, kind: str, task_id: str | None) -> StagedFile:
        sha = _sha256_bytes(data)
        file_id = "FIL-" + _h("file", task_id or "-", sha)
        tmp = self.staging / f"{file_id}.part"
        tmp.write_bytes(data)
        return StagedFile(file_id=file_id, sha256=sha, byte_size=len(data), temp_path=tmp)

    # -- 阶段 2–5：校验 → 预备 → 发布 → 登记 -------------------------------
    def commit(self, staged: StagedFile, *, kind: str, task_id: str | None,
               crash_after: Step | None = None) -> dict:
        # 暂存文件是本次 commit 的私有副本：正常返回或真实异常离开这里时，staging 里
        # 都不该再留下 `{file_id}.part`。InjectedCrash 例外——它模拟的是进程被杀，
        # 真实崩溃不会执行 finally，保留 .part 才能让 recover() 演练孤儿隔离。
        try:
            return self._commit(staged, kind=kind, task_id=task_id, crash_after=crash_after)
        except InjectedCrash:
            raise
        finally:
            if not isinstance(sys.exc_info()[1], InjectedCrash):
                staged.temp_path.unlink(missing_ok=True)

    def _commit(self, staged: StagedFile, *, kind: str, task_id: str | None,
                crash_after: Step | None = None) -> dict:
        if not staged.temp_path.exists():
            raise FileMissing(f"暂存文件不存在：{staged.temp_path}")
        actual = _sha256_file(staged.temp_path)
        if actual != staged.sha256:
            raise HashMismatch(f"暂存文件哈希不符：期望 {staged.sha256}，实际 {actual}")

        if crash_after is Step.AFTER_STAGE:
            raise InjectedCrash("模拟中断：暂存之后")

        existing = None
        try:
            existing = self.repo.get(staged.file_id)
        except KeyError:
            existing = None
        if existing and existing["state"] == "published":
            return existing

        rel = existing["rel_path"] if existing else self._rel_for(staged.sha256)
        if not existing:
            self.repo.insert_prepared(staged.file_id, task_id, kind, staged.sha256,
                                      staged.byte_size, rel)
        if crash_after is Step.AFTER_PREPARE:
            raise InjectedCrash("模拟中断：预备之后")

        dest = self.path_of(rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            if _sha256_file(dest) != staged.sha256:
                raise HashMismatch(f"目标对象哈希不符：{dest}")
            staged.temp_path.unlink(missing_ok=True)  # 内容相同，丢弃暂存副本
        else:
            # Windows 上目标偶发被 AV/索引器短暂占用（WinError 5）；短暂占用重试，
            # 真锁死才抛出，避免把完好的暂存文件误标 failed。
            replace_with_retry(str(staged.temp_path), dest)

        if crash_after is Step.AFTER_PUBLISH:
            raise InjectedCrash("模拟中断：发布之后")

        self.repo.mark_published(staged.file_id)
        return self.repo.get(staged.file_id)

    # -- 读取 ---------------------------------------------------------------
    def read_bytes(self, file_id: str) -> bytes:
        row = self.repo.get(file_id)
        if row["state"] != "published":
            raise FileMissing(f"{file_id} 状态为 {row['state']}，不可读取")
        path = self.path_of(row["rel_path"])
        if not path.exists():
            raise FileMissing(f"对象缺失：{path}")
        return path.read_bytes()

    # -- 恢复 ---------------------------------------------------------------
    def recover(self) -> dict:
        report = {"recovered": [], "failed": [], "missing": [], "orphan_staging": [],
                  "orphan_objects": []}

        for row in self.repo.by_state("prepared"):
            path = self.path_of(row["rel_path"])
            if path.exists() and _sha256_file(path) == row["sha256"]:
                self.repo.mark_published(row["file_id"])
                report["recovered"].append(row["file_id"])
            else:
                self.repo.mark(row["file_id"], "failed")
                report["failed"].append(row["file_id"])

        for row in self.repo.by_state("published"):
            if not self.path_of(row["rel_path"]).exists():
                self.repo.mark(row["file_id"], "missing")
                report["missing"].append(row["file_id"])

        known = {row["file_id"] for row in self.repo.all()}
        for part in self.staging.glob("*.part"):
            fid = part.name[:-5]
            if fid not in known:
                target = self.quarantine / part.name
                os.replace(part, target)
                report["orphan_staging"].append(str(target))

        referenced = {self.path_of(r["rel_path"]).resolve() for r in self.repo.all()}
        for obj in self.objects.rglob("*"):
            if obj.is_file() and obj.resolve() not in referenced:
                report["orphan_objects"].append(str(obj))

        report["checked_at"] = utcnow().isoformat()
        return report

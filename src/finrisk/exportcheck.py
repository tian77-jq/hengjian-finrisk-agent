"""导出拒绝判定的纯函数（无浏览器 / 无网络依赖），供执行器与单元测试共用。

背景（Phase 3C 一）：phase3a_browser_check.py 原有 N-fail 判定为一整条布尔表达式

    xf_status == 409 and final_ids == stale_ids and file_unchanged
    and "摘要" in xf_msg or "预览" in xf_msg

由于 `and` 优先级高于 `or`，等价于

    (status==409 and no_new and unchanged and "摘要" in msg) or ("预览" in msg)

即：只要拒绝报文里出现"预览"二字，其余条件（状态是否为 409、是否新增快照、
旧产物字节是否改变）全部被短路为真——一条表达式掩盖了首错。
本模块把每一项拆成可独立报告的断言，并保留 `legacy_buggy` 用以复现旧缺陷。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ExportRejectCheck:
    """一次"过期预览绑定导出被拒"的独立断言集合。

    - `status_is_409`：服务端必须返回 409；
    - `no_new_snapshot`：被拒不产生新快照（快照集合不变）；
    - `bytes_unchanged`：旧产物字节不被改变（不误判成功）；
    - `message_has_keyword`：拒绝报文含"预览/摘要"关键字，可据以定位身份。

    每一项都**先要求 status==409**，再叠加自身条件——这样"报文含预览但状态不是
    409""状态 409 但新增了快照""状态 409 但字节改变"三种反例会各自失败，
    而不是被一条 `or` 短路成通过。
    """

    status_code: int
    no_new_snapshot: bool
    bytes_unchanged: bool
    message: str
    snapshot_identity: Optional[str] = None   # 本次操作绑定的快照 ID（身份取证）

    def checks(self) -> dict[str, bool]:
        s409 = self.status_code == 409
        return {
            "status_is_409": s409,
            "no_new_snapshot": s409 and self.no_new_snapshot,
            "bytes_unchanged": s409 and self.bytes_unchanged,
            "message_has_keyword": s409
            and ("摘要" in self.message or "预览" in self.message),
        }

    def ok(self) -> bool:
        """综合判定：四项独立断言全部为真才通过。"""
        return all(self.checks().values())

    @staticmethod
    def legacy_buggy(status_code: int, no_new_snapshot: bool,
                     bytes_unchanged: bool, message: str) -> bool:
        """复现旧执行器的布尔优先级缺陷（仅用于测试，证明修复前后差异）。"""
        return (status_code == 409 and no_new_snapshot and bytes_unchanged
                and ("摘要" in message)) or ("预览" in message)


# 本项目预览/导出摘要为 sha256 的 64 字符小写十六进制完整值。
FULL_DIGEST_LENGTH = 64
UI_DIGEST_PREFIX_LENGTH = 16


def is_full_digest(value: str) -> bool:
    """完整摘要必须是 64 字符小写 hex；UI 仅展示的前 16 字符不算完整值。"""
    import re
    return bool(re.fullmatch(r"[0-9a-f]{64}", value or ""))


@dataclass(frozen=True)
class SnapshotIdentityCheck:
    """报告身份与**完整摘要**的精确核对（纯函数，可独立单测）。

    Submission v0.3 §三 修复：旧 N3 只检查 UI 的 16 字符摘要前缀 + 长度 >= 16，
    "前缀相同、后半段不同"的伪造摘要会假通过。现要求两个**完整** 64 字符摘要
    完全相等，并逐项核对任务 ID / 快照 ID / 任务版本。

    完整值来源（不使用 UI 前缀冒充完整值）：
    - expected_digest：本次预览的真实服务响应 `/api/export/preview` 的 digest；
    - observed_digest：导出后受控报告 JSON 的 digest；
    两者相等 + UI/正文只作展示前缀一致性辅助，不单独作为通过依据。
    """

    expected_task_id: str
    expected_snapshot_id: str
    expected_version: str
    expected_digest: str
    observed_task_id: str
    observed_snapshot_id: str
    observed_version: str
    observed_digest: str
    ui_digest_prefix: str = ""
    report_text: str = ""

    def checks(self) -> dict[str, bool]:
        exp_full = is_full_digest(self.expected_digest)
        obs_full = is_full_digest(self.observed_digest)
        return {
            "expected_digest_complete": exp_full,
            "observed_digest_complete": obs_full,
            # 完整值完全相等；前缀相同但后半段不同必须失败
            "digest_full_equal": exp_full and obs_full
            and self.expected_digest == self.observed_digest,
            "task_id_equal": bool(self.expected_task_id)
            and self.expected_task_id == self.observed_task_id,
            "snapshot_id_equal": bool(self.expected_snapshot_id)
            and self.expected_snapshot_id == self.observed_snapshot_id,
            "version_equal": bool(self.expected_version)
            and self.expected_version == self.observed_version,
            # UI/正文只展示前缀：仅作辅助一致性，不能替代完整比较
            "ui_prefix_matches_full": exp_full
            and bool(self.ui_digest_prefix)
            and self.expected_digest.startswith(self.ui_digest_prefix),
            "report_text_shows_prefix": exp_full
            and self.expected_digest[:UI_DIGEST_PREFIX_LENGTH] in self.report_text,
        }

    def ok(self) -> bool:
        return all(self.checks().values())

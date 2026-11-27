"""Local OCR of uploads. Its output is evidence candidate material only."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile

from ..errors import InvalidInput


def recognize(data: bytes, suffix: str) -> dict:
    launcher = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = Path(__file__).resolve().parents[3] / "tools/recognize_chat_attachment.ps1"
    if os.name != "nt" or not launcher.is_file() or not script.is_file():
        raise InvalidInput("本机图片识别服务不可用；没有从这份文件读取到原文。")
    with tempfile.TemporaryDirectory(prefix="finrisk-ocr-") as tmp:
        image = (Path(tmp) / ("upload" + suffix)).resolve()
        image.write_bytes(data)
        try:
            call = subprocess.run([str(launcher), "-NoProfile", "-NonInteractive", "-File", str(script),
                                   "-Path", str(image)], capture_output=True, timeout=45,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
            if call.returncode or len(call.stdout) > 2_000_000:
                raise ValueError("local OCR failed")
            result = json.loads(call.stdout.decode("utf-8-sig"))
        except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
            raise InvalidInput("本机无法识别这份图片或扫描件；请上传清晰截图或带文字层的 PDF。") from exc
    pages = result.get("pages") if isinstance(result, dict) else None
    if not isinstance(pages, list) or any(not isinstance(page, dict) or not isinstance(page.get("text"), str)
                                          for page in pages):
        raise InvalidInput("本机识别未返回可用结果；附件未添加。")
    if not any(page["text"].strip() for page in pages):
        raise InvalidInput("图片中没有识别出可用文字；请换一张更清晰的截图。")
    return result

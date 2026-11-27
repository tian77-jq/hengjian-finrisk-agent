"""Windows 桌面操作助手（纯标准库 / ctypes，无需 .NET 动态编译）。

用途：定时向桌面端 ChatGPT/Codex 的指定会话发送「用户已粘贴好的内容」，
并读取返回内容。本机 PowerShell Add-Type 被安全策略拦截，故改用 ctypes。

子命令：
  list                     枚举可见顶层窗口（hwnd/pid/类名/标题/坐标）
  shot --out P [--hwnd H]   全屏截图，或 PrintWindow 抓指定窗口
  activate --hwnd H         把窗口恢复到前台
  click --x X --y Y         屏幕绝对坐标单击左键
  key --key ENTER           发送单个按键（ENTER / CTRL_ENTER / ESC / CTRL_A / CTRL_C / CTRL_V）
  scroll --x X --y Y --clicks N   滚轮滚动（N 为负向下、为正向上）
  clip                      读取剪贴板纯文本（用于取回回复内容）

注意：故意不提供 type/输入命令——用户粘贴在输入框里的内容必须原样保留，
本工具只负责「触发发送」和「读回结果」，绝不重写或清空输入框。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import struct
import sys
import zlib
from ctypes import wintypes

u = ctypes.windll.user32
g = ctypes.windll.gdi32
try:
    u.SetProcessDPIAware()
except Exception:
    pass


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _write_png(path: str, w: int, h: int, raw_bgra: bytes) -> None:
    rows = []
    stride = w * 4
    for y in range(h):
        line = raw_bgra[y * stride:(y + 1) * stride]
        out = bytearray(w * 3)
        out[0::3] = line[2::4]  # B -> R
        out[1::3] = line[1::4]  # G
        out[2::3] = line[0::4]  # R -> B
        rows.append(b"\x00" + bytes(out))
    png = (b"\x89PNG\r\n\x1a\n"
           + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + _png_chunk(b"IDAT", zlib.compress(b"".join(rows), 6))
           + _png_chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)


def _list_windows() -> list[dict]:
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    rows: list[dict] = []

    def cb(hwnd, _lp):
        if not u.IsWindowVisible(hwnd):
            return True
        n = u.GetWindowTextLengthW(hwnd)
        if n == 0:
            return True
        title = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(hwnd, title, n + 1)
        cls = ctypes.create_unicode_buffer(256)
        u.GetClassNameW(hwnd, cls, 256)
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        r = RECT()
        u.GetWindowRect(hwnd, ctypes.byref(r))
        rows.append({"hwnd": int(hwnd), "pid": pid.value,
                     "class": cls.value, "title": title.value,
                     "rect": [r.left, r.top, r.right, r.bottom]})
        return True

    u.EnumWindows(proc(cb), 0)
    return rows


def cmd_list(_args) -> None:
    print(json.dumps(_list_windows(), ensure_ascii=False, indent=2))


def cmd_shot(args) -> None:
    if args.hwnd:
        hwnd = args.hwnd
        r = RECT()
        u.GetWindowRect(hwnd, ctypes.byref(r))
        w, h = r.right - r.left, r.bottom - r.top
        hdc = u.GetWindowDC(hwnd)
        memdc = g.CreateCompatibleDC(hdc)
        bmp = g.CreateCompatibleBitmap(hdc, w, h)
        g.SelectObject(memdc, bmp)
        ok = u.PrintWindow(hwnd, memdc, 2)  # PW_RENDERFULLCONTENT
        if not ok:
            print("WARN PrintWindow 返回 0，可能抓到黑屏", file=sys.stderr)
    else:
        w, h = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
        hdc = u.GetDC(0)
        memdc = g.CreateCompatibleDC(hdc)
        bmp = g.CreateCompatibleBitmap(hdc, w, h)
        g.SelectObject(memdc, bmp)
        g.BitBlt(memdc, 0, 0, w, h, hdc, 0, 0, 0x00CC0020)  # SRCCOPY

    bi = BITMAPINFOHEADER()
    bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bi.biWidth, bi.biHeight = w, -h  # top-down
    bi.biPlanes, bi.biBitCount, bi.biCompression = 1, 32, 0
    buf = ctypes.create_string_buffer(w * h * 4)
    g.GetDIBits(memdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    _write_png(args.out, w, h, buf.raw)
    print(json.dumps({"out": args.out, "width": w, "height": h,
                      "hwnd": args.hwnd}, ensure_ascii=False))


def cmd_activate(args) -> None:
    u.ShowWindow(args.hwnd, 9)  # SW_RESTORE
    u.SetForegroundWindow(args.hwnd)
    print(json.dumps({"requested": args.hwnd,
                      "foreground": int(u.GetForegroundWindow())}))


def cmd_click(args) -> None:
    u.SetCursorPos(args.x, args.y)
    u.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    u.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
    print(json.dumps({"clicked": [args.x, args.y]}))


VK = {"ENTER": 0x0D, "ESC": 0x1B, "TAB": 0x09,
      "CTRL": 0x11, "A": 0x41, "C": 0x43, "V": 0x56}


def cmd_key(args) -> None:
    seq = args.key.upper()
    ctrl = seq.startswith("CTRL_")
    main = seq[5:] if ctrl else seq
    if main not in VK:
        raise SystemExit("unknown key: " + args.key)
    if ctrl:
        u.keybd_event(VK["CTRL"], 0, 0, 0)
    u.keybd_event(VK[main], 0, 0, 0)
    u.keybd_event(VK[main], 0, 2, 0)  # KEYEVENTF_KEYUP
    if ctrl:
        u.keybd_event(VK["CTRL"], 0, 2, 0)
    print(json.dumps({"key": seq}))


def cmd_scroll(args) -> None:
    u.SetCursorPos(args.x, args.y)
    u.mouse_event(0x0800, 0, 0, args.clicks * 120, 0)  # MOUSEEVENTF_WHEEL
    print(json.dumps({"scroll": [args.x, args.y, args.clicks]}))


def cmd_clip(_args) -> None:
    CF_UNICODETEXT = 13
    if not u.OpenClipboard(0):
        raise SystemExit("OpenClipboard failed")
    try:
        h = u.GetClipboardData(CF_UNICODETEXT)
        if not h:
            print("")
            return
        k = ctypes.windll.kernel32
        k.GlobalLock.restype = ctypes.c_void_p
        p = k.GlobalLock(ctypes.c_void_p(h))
        try:
            text = ctypes.wstring_at(p) if p else ""
        finally:
            k.GlobalUnlock(ctypes.c_void_p(h))
        sys.stdout.write(text)
    finally:
        u.CloseClipboard()


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list"); p.set_defaults(fn=cmd_list)
    p = sub.add_parser("shot")
    p.add_argument("--out", required=True)
    p.add_argument("--hwnd", type=int, default=0)
    p.set_defaults(fn=cmd_shot)
    p = sub.add_parser("activate")
    p.add_argument("--hwnd", type=int, required=True)
    p.set_defaults(fn=cmd_activate)
    p = sub.add_parser("click")
    p.add_argument("--x", type=int, required=True)
    p.add_argument("--y", type=int, required=True)
    p.set_defaults(fn=cmd_click)
    p = sub.add_parser("key")
    p.add_argument("--key", required=True)
    p.set_defaults(fn=cmd_key)
    p = sub.add_parser("scroll")
    p.add_argument("--x", type=int, required=True)
    p.add_argument("--y", type=int, required=True)
    p.add_argument("--clicks", type=int, required=True)
    p.set_defaults(fn=cmd_scroll)
    p = sub.add_parser("clip"); p.set_defaults(fn=cmd_clip)

    args = ap.parse_args()
    args.fn(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

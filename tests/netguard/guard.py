"""离线测试的外发守卫（仅测试用，不进入产品运行路径）。

目的：把「离线套件没有真实外发」变成**可验证事实**，而不是一个写死的 0。
做法：在测试进程及其 Python 子进程里替换最底层的解析/连接入口，非回环目标
在建立 TCP 连接、甚至发生 DNS 查询之前就失败，并把每次阻断写成可读记录。

边界（刻意保守）：
- 只作用于测试进程；不改产品代码、不改官方 HTTPS 主机校验、不动系统
  代理/证书/防火墙。
- `injected=True` 的测试替身走进程内 opener，不经过 socket，因此不受影响。
- 回环（127.0.0.0/8、::1、localhost）、未指定地址（bind 用）、AF_UNIX 放行，
  使本地 HTTP 服务与既有 CLI/HTTP 验收照常工作。
- 故意不把「私网」整体放行：私网可达同样是外发。

启用方式：
    FINRISK_NETGUARD=1                 # 开关
    FINRISK_NETGUARD_LOG=<绝对路径>     # 阻断记录文件（JSON Lines）
子进程另需 PYTHONPATH 指向本目录，由 sitecustomize.py 自动安装。

**必须同时禁用代理**（`_disable_proxy`）。本机运行着 HTTP 代理时，`urllib`
会把 `https://api.deepseek.com` 连到 `127.0.0.1:<port>`，于是：
- 目标看起来是回环 → 守卫放行；
- 代理再把请求真的转给外部主机 → 仍然外发。
本项目实测已因此发生过一次「合成假 Key 经代理打到官方端点返回 401」。
所以守卫在安装时清空本进程环境的代理变量并把 `getproxies()` 压成空表；
只改测试进程（及其子进程）环境，不动系统代理/防火墙/证书设置。
"""
from __future__ import annotations

import ipaddress
import json
import os
import socket
import threading
import time

NETGUARD_ENV = "FINRISK_NETGUARD"
LOG_ENV = "FINRISK_NETGUARD_LOG"
BLOCKED_CODE = "FINRISK_NETGUARD_BLOCKED"

_PROXY_ENVS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY",
               "http_proxy", "https_proxy", "all_proxy", "ftp_proxy")

_LOOPBACK_NAMES = frozenset({
    "localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback",
})

_state = {"installed": False, "blocked": 0, "pid": os.getpid()}
_lock = threading.Lock()
_originals: dict[str, object] = {}


class NetGuardBlocked(OSError):
    """守卫阻断。继承 OSError，让产品的网络错误分类按「连接失败」处理。"""


def is_loopback(host) -> bool:
    """只放行回环与未指定地址；域名一律视为外部（需要解析即视为外发）。"""
    if host is None:
        return True
    if isinstance(host, (bytes, bytearray)):
        try:
            host = bytes(host).decode("idna")
        except (UnicodeDecodeError, UnicodeError):
            return False
    text = str(host).strip()
    if not text:
        return True
    text = text.strip("[]")
    if text.lower() in _LOOPBACK_NAMES:
        return True
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_unspecified


def _record(host, port, where: str, action: str = "blocked") -> dict:
    with _lock:
        _state["blocked"] = int(_state["blocked"]) + 1
        seq = int(_state["blocked"])
    rec = {"ts": round(time.time(), 3), "pid": os.getpid(), "seq": seq,
           "host": str(host), "port": port, "where": where,
           "action": action}
    path = os.environ.get(LOG_ENV)
    if path:
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:                     # 记录失败不能掩盖阻断本身
            pass
    return rec


def _disable_proxy() -> dict:
    """清掉本进程环境的代理，并把 urllib 的代理发现压成空表。

    只改测试进程（及其子进程）环境。这是让「非回环守卫」真正成立的前提：
    否则「连 127.0.0.1 的代理」看起来是回环，实际仍会发到外网。
    """
    removed = [name for name in _PROXY_ENVS if os.environ.pop(name, None) is not None]
    os.environ["NO_PROXY"] = "*"
    os.environ["no_proxy"] = "*"
    patched = []
    try:
        import urllib.request as _ur

        _ur.getproxies = lambda: {}                      # noqa: E731
        _ur.proxy_bypass = lambda host: True             # noqa: E731
        patched = ["getproxies", "proxy_bypass"]
    except Exception:                                    # pragma: no cover
        pass
    return _record("<proxy>", None, "proxy_disabled", action="proxy_disabled") | {
        "removed": removed, "patched": patched}


def _block(host, port, where: str):
    rec = _record(host, port, where)
    raise NetGuardBlocked(
        f"{BLOCKED_CODE}: 测试守卫已在 {where} 阶段阻断非回环目标 "
        f"{rec['host']}:{rec['port']}（离线套件不得外发）")


def install() -> bool:
    """幂等安装；返回本次是否真的装上了。"""
    if _state["installed"]:
        return False
    if os.environ.get(NETGUARD_ENV) != "1":
        return False

    # 先断代理：否则「连回环代理」会被放行，而代理把请求转给外网。
    _state["proxy"] = _disable_proxy()

    orig_gai = socket.getaddrinfo
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex
    _originals.update(getaddrinfo=orig_gai, connect=orig_connect,
                      connect_ex=orig_connect_ex)

    def guarded_getaddrinfo(host, port, *args, **kwargs):
        if not is_loopback(host):
            _block(host, port, "getaddrinfo")
        return orig_gai(host, port, *args, **kwargs)

    def _guard_address(sock, address, where: str):
        if getattr(sock, "family", None) not in (socket.AF_INET, socket.AF_INET6):
            return
        if not isinstance(address, tuple) or not address:
            return
        host = address[0]
        if not is_loopback(host):
            _block(host, address[1] if len(address) > 1 else None, where)

    def guarded_connect(self, address):
        _guard_address(self, address, "connect")
        return orig_connect(self, address)

    def guarded_connect_ex(self, address):
        _guard_address(self, address, "connect_ex")
        return orig_connect_ex(self, address)

    socket.getaddrinfo = guarded_getaddrinfo
    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex
    _state["installed"] = True
    return True


def installed() -> bool:
    return bool(_state["installed"])


def blocked_count() -> int:
    return int(_state["blocked"])


def read_log(path: str | os.PathLike) -> list[dict]:
    """读回阻断记录；供测试断言「守卫确实触发过」。"""
    try:
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except OSError:
        return []


def uninstall() -> None:
    """仅用于守卫自身的正反例验证：恢复原始入口。"""
    if not _state["installed"]:
        return
    if "getaddrinfo" in _originals:
        socket.getaddrinfo = _originals["getaddrinfo"]
    if "connect" in _originals:
        socket.socket.connect = _originals["connect"]
    if "connect_ex" in _originals:
        socket.socket.connect_ex = _originals["connect_ex"]
    _state["installed"] = False

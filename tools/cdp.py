"""最小 Chrome DevTools Protocol 客户端（只用标准库）。

用途：让本地 Chrome **真正打开**工作台页面，执行点击与读取 DOM，并截图留证。
这不是"真实用户验收"——操作由脚本发出，验收结论仍需人看。

为什么自己写：本项目不引入运行时依赖，也不为一次检查装 Playwright。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]


def find_browser() -> Path:
    for c in CANDIDATES:
        if Path(c).is_file():
            return Path(c)
    raise RuntimeError("没有找到 Chrome/Edge 可执行文件")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CDP:
    """一个标签页的会话。只实现本检查需要的方法。"""

    def __init__(self, browser: Path | None = None, *, width: int = 1600,
                 height: int = 1100, timeout: float = 30.0):
        # 先把所有会在 close() 里碰到的成员初始化为 None，再做任何可能抛错的事。
        # 这样 __init__ 在任何一步失败、调用 close() 时都不会因为属性不存在再抛 AttributeError，
        # 把真正的初始化错误顶掉（B2/HJ-06 打回 1）。
        self.browser: Path | None = None
        self.port: int | None = None
        self.user_dir: Path | None = None
        self.proc: subprocess.Popen | None = None
        self.sock = None
        self.ws = None
        self._id = 0
        self._rest = b""
        self.timeout = timeout
        try:
            self.browser = browser or find_browser()
            self.port = _free_port()
            self.user_dir = Path(tempfile.mkdtemp(prefix="finrisk-cdp-"))
            self.proc = subprocess.Popen(
                [str(self.browser), "--headless=new", "--disable-gpu", "--no-first-run",
                 "--no-default-browser-check", "--disable-extensions",
                 "--disable-background-networking", "--no-proxy-server", "--hide-scrollbars",
                 f"--remote-debugging-port={self.port}",
                 f"--user-data-dir={self.user_dir}",
                 f"--window-size={width},{height}", "about:blank"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._wait_devtools()
            self._open_ws()
        except BaseException:
            # 初始化失败也要把已经拿到的东西（进程 / 临时目录）收干净，不留孤儿；
            # close() 对每个成员都做了 None 守卫，这一步不会再抛 AttributeError。
            self.close()
            raise

    # -- 连接 --------------------------------------------------------------
    def _wait_devtools(self) -> None:
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{self.port}/json/version", timeout=1) as r:
                    json.loads(r.read().decode("utf-8"))
                    return
            except Exception:                       # noqa: BLE001 - 还没起来
                time.sleep(0.15)
        raise RuntimeError("DevTools 端口没有起来")

    def _pages(self) -> list[dict]:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list",
                                    timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def _open_ws(self) -> None:
        page = next(p for p in self._pages() if p["type"] == "page")
        url = page["webSocketDebuggerUrl"]
        assert url.startswith("ws://")
        host_port, path = url[5:].split("/", 1)
        host, port = host_port.split(":")
        self.sock = socket.create_connection((host, int(port)), timeout=self.timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET /{path} HTTP/1.1\r\nHost: {host_port}\r\n"
               "Upgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        head = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1")
        if "101" not in head.split("\r\n")[0]:
            raise RuntimeError(f"WebSocket 握手失败：{head}")
        accept = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        if accept not in head:
            raise RuntimeError("WebSocket 握手校验不匹配")
        self._rest = buf.split(b"\r\n\r\n", 1)[1]

    # -- 帧 ----------------------------------------------------------------
    def _send(self, text: str) -> None:
        payload = text.encode("utf-8")
        head = bytearray([0x81])                     # FIN + text
        n = len(payload)
        if n < 126:
            head.append(0x80 | n)
        elif n < 65536:
            head.append(0x80 | 126)
            head += struct.pack(">H", n)
        else:
            head.append(0x80 | 127)
            head += struct.pack(">Q", n)
        mask = os.urandom(4)
        head += mask
        head += bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(head))

    def _read(self, n: int) -> bytes:
        out = self._rest[:n]
        self._rest = self._rest[n:]
        while len(out) < n:
            chunk = self.sock.recv(min(65536, n - len(out)))
            if not chunk:
                raise RuntimeError("连接已关闭")
            out += chunk
        return out

    def _recv(self) -> str:
        data = b""
        while True:
            b1, b2 = self._read(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            chunk = self._read(length)
            if opcode == 0x8:
                raise RuntimeError("服务端关闭了连接")
            if opcode == 0x9:                       # ping
                self._send_pong(chunk)
                continue
            data += chunk
            if fin:
                return data.decode("utf-8")

    def _send_pong(self, payload: bytes) -> None:
        mask = os.urandom(4)
        head = bytes([0x8A, 0x80 | len(payload)]) + mask
        self.sock.sendall(head + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def call(self, method: str, **params):
        self._id += 1
        mid = self._id
        self._send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            msg = json.loads(self._recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(f"{method} 失败：{msg['error']}")
                return msg.get("result", {})

    # -- 便捷 --------------------------------------------------------------
    def goto(self, url: str) -> None:
        self.call("Page.enable")
        self.call("Page.navigate", url=url)
        self.wait_for("document.readyState === 'complete'")

    def js(self, expression: str, *, await_promise: bool = True):
        res = self.call("Runtime.evaluate", expression=expression, returnByValue=True,
                        awaitPromise=await_promise, userGesture=True)
        if res.get("exceptionDetails"):
            raise RuntimeError(f"页面脚本异常：{res['exceptionDetails'].get('text')}"
                               f" {res['exceptionDetails'].get('exception', {}).get('description', '')}")
        return res.get("result", {}).get("value")

    def wait_for(self, expression: str, *, timeout: float = 25.0,
                 interval: float = 0.15) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.js(f"(() => {expression})()"):
                    return
            except Exception:                       # noqa: BLE001 - 页面还在加载
                pass
            time.sleep(interval)
        raise TimeoutError(f"等待条件超时：{expression}")

    def click(self, selector: str) -> None:
        ok = self.js(f"""(() => {{
            const el = document.querySelector({json.dumps(selector)});
            if (!el) return false;
            el.click();
            return true;
        }})()""")
        if not ok:
            raise RuntimeError(f"找不到可点击元素：{selector}")

    def fill(self, selector: str, value: str) -> None:
        ok = self.js(f"""(() => {{
            const el = document.querySelector({json.dumps(selector)});
            if (!el) return false;
            el.value = {json.dumps(value)};
            el.dispatchEvent(new Event('input', {{bubbles: true}}));
            return true;
        }})()""")
        if not ok:
            raise RuntimeError(f"找不到输入元素：{selector}")

    def text(self, selector: str) -> str:
        return self.js(f"""(() => {{
            const el = document.querySelector({json.dumps(selector)});
            return el ? el.innerText : '';
        }})()""") or ""

    def shot(self, path: Path) -> Path:
        data = self.call("Page.captureScreenshot", format="png", captureBeyondViewport=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(data["data"]))
        return path

    def close(self) -> None:
        """释放本会话持有的全部资源。每个成员都可能还是 None（初始化中途失败），逐一守卫。"""
        sock = self.sock
        self.sock = None
        if sock is not None:
            sock.close()
        proc = self.proc
        self.proc = None
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:       # pragma: no cover
                proc.kill()
        # 每次 CDP() 都新建一个几十 MB 的 user-data-dir；不删就是每次泄漏一个。
        user_dir = self.user_dir
        self.user_dir = None
        if user_dir is not None:
            shutil.rmtree(user_dir, ignore_errors=True)

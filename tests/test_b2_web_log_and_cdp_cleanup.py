"""B2/HJ-05 + HJ-06 回归：Web 入口 500 要留堆栈；CDP 会话要清临时目录。

HJ-05 修前：`web/server.py` GET/POST 的兜底 `except Exception` 只回 500 JSON，
不打 traceback，服务器日志里没有堆栈。

HJ-06 修前：`tools/cdp.py` 每次 `CDP()` 用 `mkdtemp` 建 Chrome user-data-dir，
`close()` 不删，每次泄漏几十 MB；`__init__` 里 `_wait_devtools/_open_ws` 失败时
也不会 terminate Chrome 进程。本测试不起真实浏览器：Popen / find_browser / 等待 /
握手全部替换成假对象，只验证资源管理逻辑。

`tools/` 不是包、项目根也不在 sys.path（finrisk.pth 只挂了 src/），所以 cdp.py
按文件路径用 importlib 加载，不依赖 import tools.cdp。
本文件在修前跑会 fail，修后 pass。
"""
from __future__ import annotations

import importlib.util
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from finrisk.web.server import Workbench, make_server

_CDP_PATH = Path(__file__).resolve().parents[1] / "tools" / "cdp.py"


def _load_cdp():
    spec = importlib.util.spec_from_file_location("finrisk_tools_cdp", _CDP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- HJ-05

@pytest.fixture
def server(tmp_path):
    app = Workbench(db=tmp_path / "product.db", out_dir=tmp_path / "out", requested_mode="normal", port=0)
    httpd = make_server(app)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield app, httpd
    httpd.shutdown()
    httpd.server_close()


def _headers(app) -> dict:
    return {"X-Finrisk-Token": app.token}


def _get(url: str, app):
    req = urllib.request.Request(url, headers=_headers(app))
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _post(url: str, body: dict, app):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={**_headers(app), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _capture_logs(monkeypatch) -> list[str]:
    """截获 Handler.log_message 的每一次调用（原样透传给父类，不改行为）。"""
    import finrisk.web.server as server_module
    logged: list[str] = []
    original = server_module.Handler.log_message

    def capture(self, fmt, *args):
        try:
            logged.append(fmt % args if args else fmt)
        except TypeError:
            logged.append(str(fmt))
        return original(self, fmt, *args)

    monkeypatch.setattr(server_module.Handler, "log_message", capture)
    return logged


def _boom(message: str):
    def inner(*_a, **_k):
        raise RuntimeError(message)
    return inner


def test_hj05_get_500_logs_traceback(server, monkeypatch) -> None:
    app, _httpd = server
    logged = _capture_logs(monkeypatch)
    monkeypatch.setattr(app, "bootstrap", _boom("synthetic bootstrap failure"))

    status, body = _get(f"http://127.0.0.1:{app.port}/api/bootstrap", app)
    assert status == 500, body
    assert json.loads(body)["error"] == "RuntimeError"
    assert any("synthetic bootstrap failure" in line and "Traceback" in line for line in logged), \
        f"GET 500 之前没有把 traceback 写进服务器日志：{logged}"


def test_hj05_post_500_logs_traceback(server, monkeypatch) -> None:
    app, _httpd = server
    logged = _capture_logs(monkeypatch)
    chat = app.chat()
    monkeypatch.setattr(chat, "new", _boom("synthetic chat failure"))
    monkeypatch.setattr(app, "chat", lambda: chat)

    status, body = _post(f"http://127.0.0.1:{app.port}/api/chat/new", {"line": "auto"}, app)
    assert status == 500, body
    assert any("synthetic chat failure" in line and "Traceback" in line for line in logged), \
        f"POST 500 之前没有把 traceback 写进服务器日志：{logged}"


def test_hj05_4xx_paths_do_not_log_traceback(server, monkeypatch) -> None:
    """对照组：业务性 4xx 不该刷 traceback。"""
    app, _httpd = server
    logged = _capture_logs(monkeypatch)
    status, _ = _post(f"http://127.0.0.1:{app.port}/api/chat/rename-missing", {"x": 1}, app)
    assert status == 404
    status, _ = _post(f"http://127.0.0.1:{app.port}/api/chat/conversation/delete", {"conversation_id": "nope"}, app)
    assert status in (400, 404, 409)
    assert not any("Traceback" in line for line in logged), logged


# --------------------------------------------------------------------------- HJ-06

class _FakeProc:
    def __init__(self):
        self.terminated = False
        self.killed = False
        self.waited = False

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        self.waited = True
        return 0

    def kill(self):
        self.killed = True


class _FakeSock:
    def close(self):
        pass


@pytest.fixture
def cdp(monkeypatch):
    """加载 cdp.py 并替换掉真实浏览器相关的调用。"""
    module = _load_cdp()
    proc = _FakeProc()
    created: list[Path] = []
    real_mkdtemp = module.tempfile.mkdtemp

    def mkdtemp(*a, **k):
        p = real_mkdtemp(*a, **k)
        created.append(Path(p))
        return p

    monkeypatch.setattr(module, "find_browser", lambda: Path("C:/fake/chrome.exe"))
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(module.tempfile, "mkdtemp", mkdtemp)
    monkeypatch.setattr(module.CDP, "_wait_devtools", lambda self: None)
    monkeypatch.setattr(module.CDP, "_open_ws", lambda self: setattr(self, "sock", _FakeSock()))
    return {"module": module, "proc": proc, "created": created}


def test_hj06_close_removes_user_data_dir(cdp) -> None:
    session = cdp["module"].CDP()
    user_dir = session.user_dir
    assert user_dir.is_dir()
    session.close()
    assert not user_dir.exists(), "close() 没删 Chrome user-data-dir，每次泄漏几十 MB"
    assert cdp["proc"].terminated


def test_hj06_init_failure_closes_session_before_raising(cdp, monkeypatch) -> None:
    module = cdp["module"]

    def devtools_never_up(self):
        raise RuntimeError("DevTools 端口没有起来")

    monkeypatch.setattr(module.CDP, "_wait_devtools", devtools_never_up)
    with pytest.raises(RuntimeError, match="DevTools"):
        module.CDP()
    assert cdp["proc"].terminated, "初始化失败时 Chrome 进程没被 terminate"
    created = cdp["created"]
    assert created and not created[0].exists(), "初始化失败时 user-data-dir 没清理"


def test_hj06_failure_before_sock_exists_does_not_mask_original_error(cdp, monkeypatch) -> None:
    """打回 1 回归：在 self.sock / self.proc 还没赋值之前就失败（find_browser 抛错），
    close() 不能因为属性不存在再抛 AttributeError 把原始错误顶掉。"""
    module = cdp["module"]

    def no_browser():
        raise RuntimeError("没有找到 Chrome/Edge 可执行文件")

    monkeypatch.setattr(module, "find_browser", no_browser)
    with pytest.raises(RuntimeError, match="Chrome/Edge"):
        module.CDP()
    # 什么都没创建：进程没起、目录没建，close() 也不能炸
    assert cdp["created"] == []
    assert cdp["proc"].terminated is False


def test_hj06_close_is_idempotent(cdp) -> None:
    """close() 连调两次不抛，第二次什么都不做。"""
    session = cdp["module"].CDP()
    user_dir = session.user_dir
    session.close()
    session.close()
    assert not user_dir.exists()
    assert session.proc is None and session.sock is None and session.user_dir is None

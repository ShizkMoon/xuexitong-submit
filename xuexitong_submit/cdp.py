"""Chrome DevTools Protocol 直连：把 chaoxing 会话注入浏览器，代过滑块后抓页面数据。

任何 Chromium 内核浏览器（Chrome / Edge / Brave / Vivaldi）都支持，
启动时带 --remote-debugging-port 即可。Firefox 也支持 CDP (Remote Agent)。
"""
from __future__ import annotations

import contextlib
import json
import time
from typing import Any
from urllib.parse import urlparse
from urllib.request import urlopen

import websocket


class CdpError(RuntimeError):
    pass


class Browser:
    """连一个已启动的 CDP 端口的浏览器实例。"""

    def __init__(self, debug_url: str = "http://localhost:9222"):
        parsed = urlparse(debug_url)
        if parsed.scheme not in ("http", "https"):
            raise CdpError(f"debug_url 只允许 http/https: {debug_url}")
        self.debug_url = debug_url.rstrip("/")
        self._msg_id = 0
        self._ws: websocket.WebSocket | None = None

    # ---------------- 连接 ----------------

    def _http_json(self, path: str) -> Any:
        """GET http://host:port/path 拿 JSON。"""
        url = f"{self.debug_url}{path}"
        try:
            with urlopen(url) as resp:  # noqa: S310 — debug_url 已校验 scheme
                return json.loads(resp.read())
        except (OSError, json.JSONDecodeError) as exc:
            raise CdpError(f"CDP HTTP 请求失败 {url}: {exc}") from exc

    def connect(self) -> None:
        """连浏览器 WebSocket，attach 到第一个 page target（没有就开新 tab）。"""
        targets = self._http_json("/json/list")
        page = next((t for t in targets if t.get("type") == "page"), None)
        if page is None:
            page = self._http_json("/json/new")
        ws_url = page.get("webSocketDebuggerUrl")
        if not ws_url:
            raise CdpError(f"page target 没有 webSocketDebuggerUrl: {page}")
        try:
            self._ws = websocket.create_connection(ws_url, timeout=30)
        except (OSError, websocket.WebSocketException) as exc:
            raise CdpError(f"WebSocket 连接失败 {ws_url[:80]}: {exc}") from exc

    def close(self) -> None:
        if self._ws:
            with contextlib.suppress(Exception):
                self._ws.close()
            self._ws = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
        return False

    # ---------------- 底层 RPC ----------------

    def _send(self, method: str, params: dict | None = None) -> dict:
        if self._ws is None:
            raise CdpError("未连接")
        self._msg_id += 1
        self._ws.send(json.dumps({
            "id": self._msg_id,
            "method": method,
            "params": params or {},
        }))
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                raw = self._ws.recv()
            except (OSError, websocket.WebSocketException) as exc:
                raise CdpError(f"WebSocket recv 失败: {exc}") from exc
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue  # CDP 推的事件不是 JSON 就跳过
            if msg.get("id") == self._msg_id:
                if "error" in msg:
                    raise CdpError(f"{method}: {msg['error'].get('message', msg['error'])}")
                return msg.get("result", {})
        raise CdpError(f"{method} 超时")

    # ---------------- cookie ----------------

    def set_cookies(self, cookies: dict[str, str], domain: str) -> None:
        """把 {name: value} 写入浏览器。domain 如 ".chaoxing.com"。"""
        for name, value in cookies.items():
            self._send("Network.setCookie", {
                "name": name,
                "value": value,
                "domain": domain,
                "path": "/",
                "secure": True,
            })

    # ---------------- 页面 ----------------

    def navigate(self, url: str) -> None:
        self._send("Page.navigate", {"url": url})

    def evaluate(self, expression: str, return_by_value: bool = True) -> Any:
        """在当前页面跑 JS，返回结果。"""
        result = self._send("Runtime.evaluate", {
            "expression": expression,
            "returnByValue": return_by_value,
            "awaitPromise": True,
        })
        remote = result.get("result", {})
        if remote.get("type") == "object" and remote.get("subtype") == "error":
            raise CdpError(f"JS 执行失败: {remote.get('description', '')[:200]}")
        return remote.get("value")

    def get_url(self) -> str:
        return self.evaluate("location.href") or ""

    def get_html(self) -> str:
        return self.evaluate("document.documentElement.outerHTML") or ""

    def wait_for(self, expression: str, timeout: float = 120.0,
                 poll: float = 1.0, desc: str = "") -> Any:
        """轮询直到 JS 表达式为 truthy。返回最后一次 evaluate 的值。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            val = self.evaluate(expression)
            if val:
                return val
            time.sleep(poll)
        raise CdpError(f"等待超时({timeout}s): {desc or expression}")

    def screenshot(self, path: str) -> None:
        """截图存 PNG。"""
        import base64
        result = self._send("Page.captureScreenshot", {"format": "png"})
        try:
            with open(path, "wb") as f:
                f.write(base64.b64decode(result["data"]))
        except OSError as exc:
            raise CdpError(f"截图写文件失败 {path}: {exc}") from exc

    # ---------------- 网络 ----------------

    def get_response_body(self, url_contains: str, timeout: float = 10.0) -> dict | None:
        """在性能日志里找已完成的 XHR 响应。需要先 enable Network。"""
        if self._ws is None:
            raise CdpError("未连接")
        self._send("Network.enable")
        self._send("Network.clearBrowserCache")
        self._send("Page.reload", {"ignoreCache": True})
        deadline = time.time() + timeout
        found = None
        while time.time() < deadline and found is None:
            try:
                raw = self._ws.recv()
            except (OSError, websocket.WebSocketException) as exc:
                raise CdpError(f"WebSocket recv 失败: {exc}") from exc
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if msg.get("method") == "Network.responseReceived":
                resp = msg["params"]["response"]
                if url_contains in resp.get("url", ""):
                    found = msg["params"]["requestId"]
        if found:
            body = self._send("Network.getResponseBody", {"requestId": found})
            try:
                return json.loads(body.get("body", "{}"))
            except json.JSONDecodeError:
                return None
        return None


# ---------------------------------------------------------------- 便捷函数

def find_browser() -> list[str]:
    """列出系统里能跑的浏览器。先查 PATH，再查常见安装目录。"""
    import glob
    import shutil
    found = []
    # PATH 搜索
    for exe in ["chrome", "google-chrome", "chromium", "msedge",
                "microsoft-edge", "brave", "vivaldi", "firefox"]:
        path = shutil.which(exe) or shutil.which(f"{exe}.exe")
        if path:
            found.append(path)
    # Windows 常见安装路径
    if not found:
        patterns = [
            "C:/Program Files/Google/Chrome/Application/chrome.exe",
            "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe",
            "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
            "C:/Program Files/Microsoft/Edge/Application/msedge.exe",
            "C:/Program Files/Mozilla Firefox/firefox.exe",
            "C:/Program Files (x86)/Mozilla Firefox/firefox.exe",
        ]
        for pat in patterns:
            found.extend(glob.glob(pat))
    # 去重
    seen = set()
    unique = []
    for p in found:
        norm = p.replace("\\", "/").lower()
        if norm not in seen:
            seen.add(norm)
            unique.append(p)
    return unique


def launch_browser(browser_path: str, port: int = 9222,
                   url: str = "about:blank",
                   user_data_dir: str | None = None) -> None:
    """后台启动浏览器进程，带 CDP 端口。

    Chromium 系浏览器如果已经有实例在跑，不会开新的 remote-debugging 端口。
    所以需要指定 --user-data-dir 用独立 profile 启动。
    """
    import subprocess
    import tempfile
    args = [browser_path, f"--remote-debugging-port={port}"]
    if user_data_dir is None:
        user_data_dir = tempfile.mkdtemp(prefix="cdp-profile-")
    args.append(f"--user-data-dir={user_data_dir}")
    args += ["--no-first-run", "--no-default-browser-check",
              "--remote-allow-origins=*", url]
    subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

# -*- coding: utf-8 -*-
"""会话层：复用 xuexitong_mcp.client 的 cookie/登录，补上反爬识别与重试。

凭据、cookie 持久化、过期自动重登录全部交给 ChaoxingClient（与 `xxt` 命令
共用同一份 config.json / session_cookies.json），本模块不另存任何凭据。
"""

from __future__ import annotations

import random
import time
from urllib.parse import urljoin

import requests

from .errors import (AntiSpiderRequired, LoginRequired, RequestUncertain,
                     URL_ANTISPIDER_HINT, ReadOnlyWork, NetworkError, TimeoutError)


def _import_client_module():
    """导入 xuexitong_mcp.client；失败时给出可执行的修复提示。"""
    try:
        from xuexitong_mcp import client as mod
        return mod
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "导入 xuexitong_mcp 失败（%s）：本 CLI 复用 xuexitong-cli 的会话层，"
            "请先 `pip install xuexitong-cli`。" % exc) from exc


_client_mod = _import_client_module()
ChaoxingClient = _client_mod.ChaoxingClient
strip_tags = _client_mod.strip_tags
hidden_value = _client_mod.hidden_value
LOGIN_MARKERS = getattr(_client_mod, "LOGIN_MARKERS",
                        ("passport2.chaoxing.com/login", "用户登录"))

# 课表/考试/资料这些纯函数由 xuexitong-cli 提供，本包不再重写一份：
# build_ics 用服务端下发的 firstWeekDate + lessonTimeConfigArray 排时间，
# parse_exam_rows 按考试列表页的列序解析。
build_ics = _client_mod.build_ics
expand_weeks = _client_mod.expand_weeks
parse_exam_rows = _client_mod.parse_exam_rows
parse_section_times = _client_mod.parse_section_times
ms_to_date = _client_mod.ms_to_date
sanitize_filename = _client_mod.sanitize_filename

# 反爬验证页（9010）的公共入口，只用于提示，不做自动打码
URL_STUMIDDLE = "https://mooc1.chaoxing.com/visit/stucoursemiddle"

DEFAULT_TIMEOUT = 30.0
PAUSE_RANGE = (0.8, 1.5)   # 请求间隔，压低频率触发
ANTISPIDER_BACKOFF = 4.0   # 9010 拦截后的退避基数（突发限流几秒就自愈）

# stucoursemiddle 是 9010 的唯一触发点（workEnc 唯一来源）。
# 连续打它会触发限流 → 课程级最小间隔 + workEnc 会话内缓存。
STUMIDDLE_MIN_INTERVAL = 4.0   # 同一课程页两次请求的最小间隔（秒）
STUMIDDLE_BATCH_PAUSE = 3.0    # 批量扫描时课与课之间的额外间隔
_HW_RESULT_TTL = 300           # 作业列表缓存寿命（秒）：太短会反复打 work/list，太长会让状态陈旧


class WorkEncCache:
    """会话内缓存 workEnc/openc/enc，避免反复打 stucoursemiddle。

    stucoursemiddle 是 9010 的唯一触发点，但 workEnc 在同一 session 内
    对同一课程是稳定的。批量扫作业时只打一次课程页，后续复用缓存值。
    """

    def __init__(self):
        self._cache: dict[tuple, dict] = {}

    def get(self, course: dict) -> dict | None:
        key = (course["courseid"], course["clazzid"])
        return self._cache.get(key)

    def put(self, course: dict, page_html: str) -> dict:
        key = (course["courseid"], course["clazzid"])
        vals = {
            "workEnc": hidden_value(page_html, "workEnc"),
            "openc": hidden_value(page_html, "openc"),
            "enc": hidden_value(page_html, "enc"),
            "page_html": page_html,
        }
        self._cache[key] = vals
        return vals

    def drop_html(self, course: dict) -> None:
        """释放缓存的页面 HTML（enc 值保留，供 work/list 复用）。"""
        key = (course["courseid"], course["clazzid"])
        if key in self._cache:
            self._cache[key].pop("page_html", None)

    def invalidate(self, course: dict) -> None:
        """整个丢弃某门课的 workEnc/openc/enc——签名被服务器拒时别把 stale 值
        留给下一次重试。"""
        self._cache.pop((course["courseid"], course["clazzid"]), None)


def looks_like_antispider(resp: requests.Response) -> bool:
    """响应是否被 9010 拦下（重定向到 antispider 页或返回 9010 提示页）。"""
    if "antispider" in (resp.headers.get("Location") or "").lower():
        return True
    if "antispider" in str(resp.url).lower():
        return True
    ctype = (resp.headers.get("content-type") or "").lower()
    if "html" not in ctype:
        return False
    text = strip_tags(resp.text)
    return "9010" in text and "验证码" in text


def looks_like_login(resp: requests.Response) -> bool:
    return any(m in str(resp.url) or m in resp.text[:4000] for m in LOGIN_MARKERS)


LOGIN_REDIRECT_MARKERS = ("passport2.chaoxing.com", "/login", "passport.chaoxing.com")


def _redirects_to_login(resp: requests.Response) -> bool:
    """302 的 Location 是否指向登录页（写请求被踢回登录页时结果确定：没写进去）。"""
    location = str(resp.headers.get("Location") or "").lower()
    return any(marker in location for marker in LOGIN_REDIRECT_MARKERS)


def pause(low: float | None = None, high: float | None = None) -> None:
    lo, hi = PAUSE_RANGE
    time.sleep(random.uniform(low if low is not None else lo,
                              high if high is not None else hi))


def _write_once(client, method: str, url: str, **kw):
    """Bypass ChaoxingClient's relogin replay and its POST-enabled adapter retry.

    Injected clients must provide a single-attempt transport themselves. The
    bundled ChaoxingClient is handled explicitly rather than trusting .post().
    """
    kw["allow_redirects"] = False
    if isinstance(client, ChaoxingClient):
        original = client.session
        with requests.Session() as transport:
            for attr in requests.Session.__attrs__:
                if attr != "adapters":
                    setattr(transport, attr, getattr(original, attr))
            # New Session adapters use max_retries=0. Sharing cookies preserves
            # cookie updates without copying credentials into another file.
            return transport.request(method, url, **kw)
    return getattr(client, method.lower())(url, **kw)


def request_with_retry(client, method: str, url: str, *, retries: int = 2,
                       antispider_retries: int = 3, backoff: float = 1.0,
                       log=None, **kw) -> requests.Response:
    """安全读取可退避重试；写入的网络错误/5xx 不重放。

    9010 分两种：突发限流（隔几秒自己恢复，实测连打课程中间页时常见）和真被
    风控盯上（一直拦，只能人工过验证码）。所以拦截先按 antispider_retries 退避
    重试，连续被拦才抛 AntiSpiderRequired——一次 202 就报错会满屏假警报。

    退避阶梯：4s → 15s → 45s（突发限流通常 10-30 秒自愈，长尾到 2 分钟）。

    读取复用 client 的自动重登录；写入绕过已知客户端的隐式重试和自动跳转。
    无幂等键或服务端事务凭据，无法据此保证业务上的 exactly-once。
    """
    kw.setdefault("timeout", DEFAULT_TIMEOUT)
    method = method.upper()
    safe = method in {"GET", "HEAD", "OPTIONS"}
    if not safe:
        try:
            resp = _write_once(client, method, url, **kw)
        except requests.RequestException as exc:
            raise RequestUncertain(
                f"{method} 请求结果不确定，未自动重试；请先读取服务器状态",
                method=method, url=url, cause=exc) from exc
        if 300 <= resp.status_code < 400 and _redirects_to_login(resp):
            # 重定向到登录页 = 写请求肯定没进去（区别于 5xx/超时的不确定）
            raise LoginRequired(
                f"{method} 被 302 到登录页：cookie 已失效，这次请求没有写入服务器，"
                "请重新登录后重试")
        if resp.status_code >= 500 or 300 <= resp.status_code < 400:
            raise RequestUncertain(
                f"{method} 返回 HTTP {resp.status_code}，结果不确定，未自动重试",
                method=method, url=url, response=resp)
        if looks_like_antispider(resp):
            raise AntiSpiderRequired(f"{method} 请求被拦截，未自动重试")
        return resp
    fn = getattr(client, method.lower())
    # 9010 退避阶梯：越长越能熬过去
    spider_backoffs = [4.0, 15.0, 45.0]
    last: Exception | None = None
    blocked = 0
    attempt = 0
    while attempt <= retries:
        try:
            resp = fn(url, **kw)
        except requests.Timeout as exc:
            last = TimeoutError(f"{method.upper()} {url} 超时: {exc}")
        except requests.ConnectionError as exc:
            last = NetworkError(f"{method.upper()} {url} 连接失败: {exc}")
        except requests.RequestException as exc:
            last = exc
        else:
            if looks_like_antispider(resp):
                blocked += 1
                if blocked > antispider_retries:
                    raise AntiSpiderRequired(
                        f"{method.upper()} {url} → {resp.status_code}"
                        f"（退避重试 {antispider_retries} 次仍被拦，累计 {blocked} 次）")
                wait = spider_backoffs[min(blocked - 1, len(spider_backoffs) - 1)]
                if log is not None:
                    log(f"9010 拦截（第 {blocked} 次），退避 {wait:.0f}s…")
                time.sleep(wait)
                continue
            if resp.status_code < 500:
                return resp
            last = requests.HTTPError(f"{resp.status_code} {url}")
        attempt += 1
        if attempt <= retries:
            time.sleep(backoff * attempt + random.uniform(0, 0.5))
    raise RuntimeError(f"请求失败（已重试 {retries} 次）：{method.upper()} {url} — {last}")


class XxtSession:
    """ChaoxingClient 的薄包装：登录检查 + 统一请求 + 页面抓取 + 9010 限流管理。"""

    def __init__(self, client=None, timeout: float = DEFAULT_TIMEOUT):
        self.client = client if client is not None else ChaoxingClient(timeout=timeout)
        self.timeout = timeout
        if hasattr(self.client, "timeout"):
            # Client-owned readers/login also issue HTTP outside these wrappers.
            self.client.timeout = timeout
        self._workenc_cache = WorkEncCache()
        self._last_stumiddle = 0.0  # 上次打 stucoursemiddle 的时间戳
        self._log = None            # nav.session_for 会接上 LOG.debug（9010/限流日志）

    # ---------------- 登录 ----------------

    def ensure_login(self) -> str:
        """确保登录态可用，返回一句状态描述；失败抛 LoginRequired。"""
        res = self.client.ensure_login()
        if not res.ok:
            raise LoginRequired(f"未登录：{res.msg}")
        return res.msg

    # ---------------- 请求 ----------------

    def get(self, url: str, **kw) -> requests.Response:
        kw.setdefault("timeout", self.timeout)
        # ChaoxingClient.get inspects resp.text for login markers. For media
        # this consumes the entire body before iter_content can stream it.
        transport = (self.client.session
                     if kw.get("stream") and isinstance(self.client, ChaoxingClient)
                     else self.client)
        return request_with_retry(transport, "GET", url,
                                  log=getattr(self, "_log", None), **kw)

    def post(self, url: str, data, **kw) -> requests.Response:
        kw.setdefault("timeout", self.timeout)
        return request_with_retry(self.client, "POST", url, data=data,
                                  log=getattr(self, "_log", None), **kw)

    def get_text(self, url: str, *, referer: str | None = None, **kw) -> str:
        headers = dict(kw.pop("headers", {}) or {})
        if referer:
            headers.setdefault("Referer", referer)
        resp = self.get(url, headers=headers, **kw)
        if looks_like_login(resp):
            raise LoginRequired("页面跳到了登录页：cookie 已失效且自动重登录未成功")
        return resp.text

    # ---------------- 导航 ----------------

    def course_page(self, course: dict) -> str:
        """课程中间页（带 9010 识别 + 课程级限流 + workEnc 缓存）。

        stucoursemiddle 是 9010 的唯一触发点（workEnc 唯一来源）。
        同一课程会话内缓存 workEnc，不同课程间强制最小间隔，压住触发率。

        xxt 的 fetch_homework 内部用自己的请求路径，反爬提示页会被它当成
        「缺 workEnc」报出来；要分清“作业功能未开放”和“被反爬拦了”，
        就得走本模块这条会抛 AntiSpiderRequired 的路。
        """
        # 缓存命中直接返回缓存的页面 HTML
        cached = self._workenc_cache.get(course)
        if cached and cached.get("workEnc") and cached.get("page_html"):
            return cached["page_html"]

        # 课程级限流：距上次 stucoursemiddle 不足最小间隔就等
        now = time.time()
        elapsed = now - self._last_stumiddle
        if elapsed < STUMIDDLE_MIN_INTERVAL:
            wait = STUMIDDLE_MIN_INTERVAL - elapsed
            if _log := getattr(self, '_log', None):
                _log(f"stucoursemiddle 限流：距上次 {elapsed:.0f}s，等 {wait:.0f}s")
            time.sleep(wait + random.uniform(0.5, 2.0))
        self._last_stumiddle = time.time()

        resp = self.get(URL_STUMIDDLE, params={
            "courseid": course["courseid"], "clazzid": course["clazzid"],
            "cpi": course["cpi"], "ismooc2": 1, "v": 2},
            headers={"Referer": "https://mooc1.chaoxing.com/visit/interaction"})
        # 缓存 workEnc + 页面 HTML 供后续复用
        self._workenc_cache.put(course, resp.text)
        return resp.text

    def fetch_homework_cached(self, course: dict) -> dict:
        """作业列表：优先用缓存的 workEnc 调 work/list，不走 stucoursemiddle。

        xxt 的 fetch_homework 每次都要先打 stucoursemiddle 拿 workEnc——
        这是 9010 的唯一触发源。本方法把 workEnc 缓存复用，批量扫课时
        每门课只打一次 stucoursemiddle，后续直接调 work/list。
        """
        import re
        from urllib.parse import unquote

        key = (course["courseid"], course["clazzid"])
        now = time.time()
        if not hasattr(self, '_hw_result_cache'):
            self._hw_result_cache = {}
        result_cached = self._hw_result_cache.get(key)
        if result_cached and now - result_cached[0] < _HW_RESULT_TTL:
            return result_cached[1]

        # 拿 workEnc（缓存优先，miss 才打 stucoursemiddle）
        enc_vals = self._workenc_cache.get(course)
        if not enc_vals or not enc_vals.get("workEnc"):
            page_html = self.course_page(course)  # 内部已做限流+缓存
            enc_vals = self._workenc_cache.get(course) or {}
            if not enc_vals.get("workEnc"):
                raise RuntimeError(
                    "课程页未生成作业签名（workEnc），可能未开放作业功能；"
                    "同名多班时可加 --clazzid 指定另一班（CLI），"
                    "或换更完整的课名重试")

        r = self.get("https://mooc1.chaoxing.com/mooc2/work/list", params={
            "courseId": course["courseid"], "classId": course["clazzid"],
            "cpi": course["cpi"],
            "ut": "s", "openc": enc_vals["openc"], "enc": enc_vals["workEnc"],
            "t": int(time.time() * 1000), "stuenc": enc_vals["enc"],
            "isdisplaytable": 2})
        # workEnc 用过后 page_html 就没用了，释放内存（每门课 ~50KB）
        self._workenc_cache.drop_html(course)
        html = r.text
        if "没有此页面访问权限" in html:
            # 签名被拒：缓存的 workEnc 已 stale，丢掉再报错，别让下次重试又用一遍
            self._workenc_cache.invalidate(course)
            raise RuntimeError("作业页签名校验失败（动态 enc），请稍后重试")
        m_prog = re.search(r"<span>(\d+)/(\d+)</span>\s*</div>\s*</div>", html)
        items = re.findall(
            r'<li onclick="goTask\(this\);" data="([^"]+)"[\s\S]*?'
            r'<p class="overHidden2 fl">([^<]+)</p>[\s\S]*?<p class="status fl">([^<]*)</p>', html)
        result = {
            "progress": (int(m_prog.group(1)), int(m_prog.group(2))) if m_prog else None,
            "items": [{"index": i + 1, "title": t.strip(), "status": s.strip(),
                       "url": unquote(u)}
                      for i, (u, t, s) in enumerate(items)],
        }
        self._hw_result_cache[key] = (now, result)
        return result

    def open_work(self, work_url: str) -> tuple[str, str]:
        """作业列表里的 task 链接 → (作答页 URL, HTML)。

        task 页 302 到 dowork（可作答）或 preview（只读）。不直接拼 answerId
        打 dowork，是因为那条路径会被判定为操作异常（9010）。
        """
        resp = self.get(work_url, allow_redirects=False,
                        headers={"Referer": "https://mooc1.chaoxing.com/mooc-ans/mooc2/work/list"})
        location = resp.headers.get("Location") or ""
        target = urljoin(work_url, location) if location else resp.url
        if "/work/preview" in target:
            raise ReadOnlyWork(
                "该作业是只读预览页（已截止/已提交/已批阅），不能再作答或提交")
        pause()
        html = self.get_text(target, referer=work_url)
        return target, html

    def invalidate_homework_cache(self, course: dict | None = None) -> None:
        """作业列表缓存失效：提交/暂存成功后状态已变，下次必须重新拉列表。"""
        cache = getattr(self, "_hw_result_cache", None)
        if not isinstance(cache, dict):
            return
        if course is None:
            cache.clear()
        else:
            cache.pop((course["courseid"], course["clazzid"]), None)

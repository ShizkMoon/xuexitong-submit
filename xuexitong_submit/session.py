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
URL_ANTISPIDER_HINT = "https://i.chaoxing.com"
URL_STUMIDDLE = "https://mooc1.chaoxing.com/visit/stucoursemiddle"

DEFAULT_TIMEOUT = 30.0
PAUSE_RANGE = (0.8, 1.5)   # 请求间隔，压低频率触发
ANTISPIDER_BACKOFF = 4.0   # 9010 拦截后的退避基数（突发限流几秒就自愈）


class AntiSpiderRequired(RuntimeError):
    """命中 9010 反爬拦截：必须人工在浏览器过验证码，程序不代过。"""

    def __init__(self, detail: str = ""):
        msg = (f"触发学习通反爬验证（9010）。请用浏览器打开 {URL_ANTISPIDER_HINT} "
               f"登录并手动完成图片验证码，然后重试。")
        if detail:
            msg += f"\n详情：{detail}"
        super().__init__(msg)


class LoginRequired(RuntimeError):
    """cookie 失效且自动重登录失败。"""


class WorkNotEditable(RuntimeError):
    """作业已截止/已提交，作答页只读。"""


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


def pause(low: float | None = None, high: float | None = None) -> None:
    lo, hi = PAUSE_RANGE
    time.sleep(random.uniform(low if low is not None else lo,
                              high if high is not None else hi))


def request_with_retry(client, method: str, url: str, *, retries: int = 2,
                       antispider_retries: int = 2, backoff: float = 1.0,
                       **kw) -> requests.Response:
    """统一出口：网络错误/5xx 退避重试，9010 拦截先退避再认定。

    9010 分两种：突发限流（隔几秒自己恢复，实测连打课程中间页时常见）和真被
    风控盯上（一直拦，只能人工过验证码）。所以拦截先按 antispider_retries 退避
    重试，连续被拦才抛 AntiSpiderRequired——一次 202 就报错会满屏假警报。

    走 client.get/post 而不是 client.session，是为了复用它的「登录态失效自动
    重登录一次」；重试只覆盖网络层与 5xx，业务层 4xx 原样返回给调用方判断。
    """
    kw.setdefault("timeout", DEFAULT_TIMEOUT)
    fn = client.get if method.upper() == "GET" else client.post
    last: Exception | None = None
    blocked = 0
    attempt = 0
    while attempt <= retries:
        try:
            resp = fn(url, **kw)
        except requests.RequestException as exc:
            last = exc
        else:
            if looks_like_antispider(resp):
                blocked += 1
                if blocked > antispider_retries:
                    raise AntiSpiderRequired(
                        f"{method.upper()} {url} → {resp.status_code}"
                        f"（退避重试 {antispider_retries} 次仍被拦）")
                time.sleep(ANTISPIDER_BACKOFF * blocked)
                continue
            if resp.status_code < 500:
                return resp
            last = requests.HTTPError(f"{resp.status_code} {url}")
        attempt += 1
        if attempt <= retries:
            time.sleep(backoff * attempt + random.uniform(0, 0.5))
    raise RuntimeError(f"请求失败（已重试 {retries} 次）：{method.upper()} {url} — {last}")


class XxtSession:
    """ChaoxingClient 的薄包装：登录检查 + 统一请求 + 页面抓取。"""

    def __init__(self, client=None, timeout: float = DEFAULT_TIMEOUT):
        self.client = client or ChaoxingClient()
        self.timeout = timeout

    # ---------------- 登录 ----------------

    def ensure_login(self) -> str:
        """确保登录态可用，返回一句状态描述；失败抛 LoginRequired。"""
        res = self.client.ensure_login()
        if not res.ok:
            raise LoginRequired(f"未登录：{res.msg}")
        return res.msg

    # ---------------- 请求 ----------------

    def get(self, url: str, **kw) -> requests.Response:
        return request_with_retry(self.client, "GET", url, **kw)

    def post(self, url: str, data, **kw) -> requests.Response:
        return request_with_retry(self.client, "POST", url, data=data, **kw)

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
        """课程中间页（带 9010 识别）。

        xxt 的 fetch_homework 内部用自己的请求路径，反爬提示页会被它当成
        「缺 workEnc」报出来；要分清“作业功能未开放”和“被反爬拦了”，
        就得走本模块这条会抛 AntiSpiderRequired 的路。
        """
        resp = self.get(URL_STUMIDDLE, params={
            "courseid": course["courseid"], "clazzid": course["clazzid"],
            "cpi": course["cpi"], "ismooc2": 1, "v": 2},
            headers={"Referer": "https://mooc1.chaoxing.com/visit/interaction"})
        return resp.text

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
            raise WorkNotEditable(
                "该作业是只读预览页（已截止/已提交/已批阅），不能再作答或提交")
        pause()
        html = self.get_text(target, referer=work_url)
        return target, html

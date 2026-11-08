# -*- coding: utf-8 -*-
"""会话与导航：登录态、课名→课程、作业列表/详情、作答页。

cli.py（既有子命令）和 readside.py（只读看板）都要走这条路，抽出来避免两边
各写一份「9010 还是真的没开放」的分辨逻辑。
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from .models import LOG, DoworkPage
from .pages import parse_dowork
from .session import (AntiSpiderRequired, XxtSession, hidden_value, pause,
                      looks_like_login, strip_tags, _client_mod)


def session_for(args) -> XxtSession:
    sess = XxtSession(timeout=getattr(args, "timeout", 30.0))
    sess._log = LOG.debug  # 9010 退避/限流等内部日志走 LOG.debug
    LOG.debug(f"凭据目录：{sess.client.config_dir}")
    LOG.debug(f"登录态：{sess.ensure_login()}")
    return sess


def resolve_course(sess: XxtSession, name: str = "", course_id: str = "",
                   class_id: str = "") -> dict:
    """Select one course without silently choosing a duplicate-name class."""
    name, course_id, class_id = (str(value or "").strip()
                                 for value in (name, course_id, class_id))
    if not (name or course_id or class_id):
        raise ValueError("请指定课名或 --course-id/--class-id")
    courses = sess.client.fetch_courses()
    candidates = [course for course in courses
                  if (not course_id or str(course.get("courseid", "")) == course_id)
                  and (not class_id or str(course.get("clazzid", "")) == class_id)]
    if name:
        exact = [course for course in candidates if course.get("name") == name]
        candidates = exact or [course for course in candidates
                               if name in course.get("name", "")]
    if not candidates:
        raise ValueError("没有匹配的课程，请核对课名、course-id 和 class-id")
    if len(candidates) != 1:
        listing = "；".join(
            f"{c.get('name', '')}(course-id={c.get('courseid', '')},"
            f"class-id={c.get('clazzid', '')})" for c in candidates)
        raise ValueError(f"课程选择不唯一，请用 --course-id/--class-id 指定：{listing}")
    return candidates[0]


def course_page_ok(sess: XxtSession, course: dict) -> bool:
    """课程页是否正常（True=带 workEnc 签名）；被 9010 拦住（退避重试后仍拦）时抛
    AntiSpiderRequired。

    xxt 的 fetch_homework 自己发请求，9010 提示页（202 + 「【9010】操作异常」）
    会被它当成「缺 workEnc」报出来，所以失败后要单独重取一次课程页分辨。
    """
    pause()
    return bool(hidden_value(sess.course_page(course), "workEnc"))


def work_items(sess: XxtSession, course: dict) -> list[dict]:
    """作业列表。走 fetch_homework_cached（workEnc 会话缓存，减少 stucoursemiddle 触发）。
    失败时先分辨是反爬还是真的没开放，正常就退避重试。"""
    last: RuntimeError | None = None
    for attempt in range(3):
        try:
            return sess.fetch_homework_cached(course)["items"]
        except RuntimeError as exc:
            last = exc
            LOG.debug(f"作业列表拉取失败（第 {attempt + 1} 次）：{exc}")
            if not course_page_ok(sess, course):
                raise
    raise RuntimeError(f"{last}（连试 3 次；期间若触发过 9010，请先去浏览器过验证码）")


def work_id_of(item: dict) -> str:
    for key in ("workId", "work_id"):
        if item.get(key) not in (None, ""):
            return str(item[key])
    query = parse_qs(urlparse(str(item.get("url") or "")).query)
    for key in ("workId", "workid", "workRelationId"):
        if query.get(key):
            return query[key][0]
    return ""


def work_item(sess: XxtSession, course: dict, index: int | None = None, *,
              work_id: str = "", title: str = "") -> dict:
    items = work_items(sess, course)
    if not items:
        raise ValueError(f"「{course['name']}」没有作业（或作业功能未开放）")
    if index is not None and (not isinstance(index, int) or not 1 <= index <= len(items)):
        raise ValueError(f"「{course['name']}」共 {len(items)} 份作业，序号 {index} 越界")
    if index is None and not (work_id or title):
        raise ValueError("请指定 --work-id/--title/--index")
    title_items = items
    if title:
        exact = [item for item in items if item.get("title") == title]
        title_items = exact or [item for item in items
                                if title in str(item.get("title") or "")]
    candidates = [(position, item) for position, item in enumerate(items, 1)
                  if (not work_id or work_id_of(item) == str(work_id))
                  and (index is None or position == index)
                  and item in title_items]
    if not candidates:
        raise ValueError("作业选择没有匹配项，或 work-id/title/index 指向不同作业")
    if len(candidates) != 1:
        listing = "；".join(f"{position}:{item.get('title', '')}(work-id={work_id_of(item)})"
                           for position, item in candidates)
        raise ValueError(f"作业选择不唯一，请指定 --work-id：{listing}")
    position, item = candidates[0]
    return {**item, "index": position}


def resolve_work(sess: XxtSession, course_name: str = "", *, course_id: str = "",
                 class_id: str = "", work_id: str = "", title: str = "",
                 index: int | None = None) -> tuple[dict, dict]:
    if course_name or course_id or class_id:
        course = resolve_course(sess, course_name, course_id, class_id)
        return course, work_item(sess, course, index, work_id=work_id, title=title)
    if not (work_id or title):
        raise ValueError("未指定课程时，必须使用 --work-id 或 --title")
    matches = []
    incomplete = []
    for course in sess.client.fetch_courses():
        try:
            items = work_items(sess, course)
        except AntiSpiderRequired:
            raise
        except (RuntimeError, ValueError) as exc:
            incomplete.append(f"{course.get('name', '')}({type(exc).__name__})")
            continue
        candidates = [item for item in items
                      if (not work_id or work_id_of(item) == str(work_id))]
        if title:
            candidates = [item for item in candidates if title in str(item.get("title") or "")]
        for position, item in enumerate(items, 1):
            if item in candidates and (index is None or index == position):
                matches.append((course, {**item, "index": position}))
    if incomplete:
        raise RuntimeError("跨课程查询未完成，不能确认唯一作业：" + "；".join(incomplete))
    if title:
        exact = [pair for pair in matches if pair[1].get("title") == title]
        matches = exact or matches
    if not matches:
        raise ValueError("没有匹配的作业")
    if len(matches) != 1:
        listing = "；".join(f"{course.get('name', '')}/{item.get('title', '')}"
                           f"(work-id={work_id_of(item)})" for course, item in matches)
        raise ValueError(f"跨课程作业选择不唯一，请指定课程或 work-id：{listing}")
    return matches[0]


def work_detail(sess: XxtSession, course: dict, index: int | None = None, *,
                work_id: str = "", title: str = "") -> dict:
    item = work_item(sess, course, index, work_id=work_id, title=title)
    html = sess.get_text(item["url"])
    detail = _client_mod.parse_homework_detail(html)
    return {**detail, "index": item["index"], "status": item.get("status", ""),
            "title": detail.get("title") or item.get("title", "")}


def _normalized_status(status: str) -> str:
    status = re.sub(r"\s+", "", str(status or ""))
    if any(marker in status for marker in ("未交", "未提交", "未完成", "未作答", "待完成", "待做")):
        return "pending"
    if any(marker in status for marker in ("已交", "已提交", "已完成", "已批阅",
                                            "已批改", "已评阅", "待批阅", "待批改", "已评分")):
        return "submitted"
    return "unknown"


def verify_work_status(sess: XxtSession, page: DoworkPage | None = None,
                       course: dict | None = None, work_url: str | None = None,
                       work_id: str = "") -> dict:
    """Refresh read-only evidence after a write; never replay the submission.

    A preview page or HTTP 200 alone does not prove a submission. Returned
    evidence contains no signed URLs, tokens, raw HTML, or request headers.
    """
    target_id = str(work_id or work_id_of({"url": work_url}) or
                    (page.work_id if page else ""))
    result = {"state": "unknown", "confirmedSubmitted": False, "workId": target_id,
              "status": "", "title": page.title if page else "", "score": None,
              "sources": [], "errors": []}
    supplied_url_id = work_id_of({"url": work_url})
    if target_id and supplied_url_id and supplied_url_id != target_id:
        result["errors"].append("详情链接与目标 work-id 不一致")
        work_url = None
    if course is None and page and page.course_id and page.class_id:
        course = {"courseid": page.course_id, "clazzid": page.class_id,
                  "cpi": page.cpi, "name": ""}
    if course is not None:
        key = (course["courseid"], course["clazzid"])
        for owner, attr in ((sess, "_hw_result_cache"), (sess.client, "_hw_cache")):
            cache = getattr(owner, attr, None)
            if isinstance(cache, dict):
                cache.pop(key, None)
        try:
            items = work_items(sess, course)
            selected = [item for item in items
                        if target_id and work_id_of(item) == target_id]
            if not selected and not target_id and work_url:
                selected = [item for item in items if item.get("url") == work_url]
            if len(selected) == 1:
                item = selected[0]
                result.update({"workId": work_id_of(item) or target_id,
                               "title": item.get("title", ""),
                               "status": item.get("status", "")})
                result["sources"].append("refreshed-work-list")
                work_url = item.get("url") or work_url
            else:
                result["errors"].append("刷新列表后无法唯一定位作业")
        except Exception as exc:
            # Exception text may contain signed task URLs or cookies.
            result["errors"].append(f"刷新作业列表失败：{type(exc).__name__}")
    state = _normalized_status(result["status"])
    if work_url:
        try:
            resp = sess.get(work_url)
            if resp.status_code >= 400 or looks_like_login(resp):
                raise RuntimeError("detail unavailable")
            detail = _client_mod.parse_homework_detail(resp.text)
            result["score"] = detail.get("score")
            if not result["title"]:
                result["title"] = detail.get("title") or ""
            result["sources"].append("task-detail")
            # Restrict text evidence to explicit status labels or isolated UI
            # status text; arbitrary answer prose is not submission evidence.
            text = strip_tags(resp.text)
            marker = re.search(
                r"(?:提交状态|作业状态|完成状态|状态)\s*[:：]\s*"
                r"(未提交|未交|未完成|已提交|已交|已完成|待批阅|已批阅|待批改|已批改)", text)
            detail_state = _normalized_status(marker.group(1)) if marker else "unknown"
            if state != "unknown" and detail_state != "unknown" and state != detail_state:
                state = "unknown"
                result["errors"].append("列表状态与详情状态不一致")
            elif detail_state != "unknown":
                state = detail_state
            elif state == "unknown" and result["score"] is not None:
                state = "submitted"
        except Exception as exc:
            result["errors"].append(f"读取作业详情失败：{type(exc).__name__}")
    result["state"] = state
    result["confirmedSubmitted"] = state == "submitted"
    return result


def open_page(sess: XxtSession, course: dict, index: int) -> DoworkPage:
    """课程 + 序号 → 解析好的作答页。"""
    item = work_item(sess, course, index)
    LOG.step(f"作业 {index}：{item['title']}（{item['status']}）")
    url, html = sess.open_work(item["url"])
    page = parse_dowork(html, url)
    LOG.debug(f"作答页：{url}")
    return page


def context_page(sess: XxtSession, course_name: str | None,
                  index: int | None) -> DoworkPage:
    """上传凭据只存在于作答页；没指定作业时找第一份未交的作业借凭据。"""
    if course_name:
        return open_page(sess, resolve_course(sess, course_name), index or 1)
    LOG.step("未指定 --course/--index，正在找一份未交作业借上传凭据…")
    for course in sess.client.fetch_courses():
        try:
            items = work_items(sess, course)
        except AntiSpiderRequired:
            raise
        except RuntimeError as exc:
            LOG.debug(f"{course['name']}：{exc}")
            continue
        for item in items:
            if item["status"] == "未交":
                LOG.step(f"用「{course['name']}」的作业 {item['index']}：{item['title']}")
                url, html = sess.open_work(item["url"])
                return parse_dowork(html, url)
    raise ValueError("没找到可用的作答页来取上传凭据：请用 --course 指定一门有未交作业的课")



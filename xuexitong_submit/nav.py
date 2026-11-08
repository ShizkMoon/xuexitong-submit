# -*- coding: utf-8 -*-
"""会话与导航：登录态、课名→课程、作业列表/详情、作答页。

cli.py（既有子命令）和 readside.py（只读看板）都要走这条路，抽出来避免两边
各写一份「9010 还是真的没开放」的分辨逻辑。
"""

from __future__ import annotations

from .models import LOG, DoworkPage
from .pages import parse_dowork
from .session import (AntiSpiderRequired, XxtSession, hidden_value, pause)


def session_for(args) -> XxtSession:
    sess = XxtSession(timeout=getattr(args, "timeout", 30.0))
    sess._log = LOG.debug  # 9010 退避/限流等内部日志走 LOG.debug
    LOG.debug(f"凭据目录：{sess.client.config_dir}")
    LOG.debug(f"登录态：{sess.ensure_login()}")
    return sess


def resolve_course(sess: XxtSession, name: str) -> dict:
    course = sess.client.find_course(name)
    if course:
        LOG.debug(f"课程：{course['name']}（courseid={course['courseid']} "
                  f"clazzid={course['clazzid']} cpi={course['cpi']}）")
        return course
    names = [c["name"] for c in sess.client.fetch_courses()]
    raise ValueError(f"没找到课名包含「{name}」的课程。现有课程：\n  "
                     + "\n  ".join(names))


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


def work_item(sess: XxtSession, course: dict, index: int) -> dict:
    items = work_items(sess, course)
    if not items:
        raise ValueError(f"「{course['name']}」没有作业（或作业功能未开放）")
    if not 1 <= index <= len(items):
        raise ValueError(f"「{course['name']}」共 {len(items)} 份作业，序号 {index} 越界")
    return items[index - 1]


def work_detail(sess: XxtSession, course: dict, index: int) -> dict:
    try:
        return sess.client.fetch_homework_detail(course, index)
    except RuntimeError as exc:
        LOG.debug(f"作业详情拉取失败：{exc}")
        if not course_page_ok(sess, course):
            raise
        return sess.client.fetch_homework_detail(course, index)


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



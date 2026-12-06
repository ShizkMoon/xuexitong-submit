# -*- coding: utf-8 -*-
"""签到：位置签到与二维码签到（HTTP，走移动端接口）。

端点取自公开实现（exqlnet/chaoxing_sign、ziiing-lx/signscript）的同一个协议：
  1. 预签：GET https://mobilelearn.chaoxing.com/newsign/preSign
       ?courseId=&classId=&activePrimaryId=&general=1&sys=1&ls=1&appType=15&activeId=
  2. 提交：GET https://mobilelearn.chaoxing.com/pptSign/stuSignajax
       位置签到：activeId & uid & fid & latitude & longitude & address & name & ifTiJiao=1
       二维码签到：enc & name & uid & fid
两个接口都吃 cookie 登录态，所以直接复用 XxtSession 的会话。

本账号没有正在进行的签到活动，真站调用结果（成功/失败与返回体）见 README；
未验证的部分在函数注释里逐条标明。
"""

from __future__ import annotations

import json

from .models import LOG
from .nav import session_for
from .session import XxtSession

URL_PRESIGN = "https://mobilelearn.chaoxing.com/newsign/preSign"
URL_STUSIGN = "https://mobilelearn.chaoxing.com/pptSign/stuSignajax"
APP_TYPE = "15"
SUCCESS_TEXT_MARKERS = ("成功", "已签到")
FAILURE_TEXT_MARKERS = ("失败", "错误")


class SignRejected(RuntimeError):
    """签到接口明确拒绝（活动结束/不在范围/已签到等）。"""


def _looks_ok(text: str, status_code: int) -> bool:
    """成功只看精确字段，不用子串猜。

    JSON 响应：status is True / result == 1 / success is True 才算成功，
    否则只有 msg「含成功且不含失败」才认；纯文本响应同一规则。
    这样 '"success":false'、「签到失败」这类反例不会再被当成成功。
    """
    text = text or ""
    body = None
    try:
        body = json.loads(text)
    except ValueError:
        pass
    if isinstance(body, dict):
        if (body.get("status") is True or body.get("result") == 1
                or body.get("success") is True):
            return True
        message = str(body.get("msg") or body.get("message") or "")
    elif body is not None:
        return False
    else:
        message = text
    return (any(marker in message for marker in SUCCESS_TEXT_MARKERS)
            and not any(marker in message for marker in FAILURE_TEXT_MARKERS))


def _get(sess: XxtSession, url: str, params: dict, referer: str) -> tuple[int, str]:
    """直接走 client 的 requests.Session：签到接口用 500/纯文本表示业务失败，
    不套 request_with_retry（它会把 5xx 当传输错误重试并抛异常，吞掉返回体）。"""
    resp = sess.client.session.get(url, params=params, timeout=sess.timeout, headers={
        "Referer": referer,
        "User-Agent": ("Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/104.0 Mobile Safari/537.36"),
    })
    return resp.status_code, resp.text


def presign(sess: XxtSession, active_id: str, course_id: str, class_id: str) -> tuple[int, str]:
    """预签：让服务端把这次签到挂到当前会话上（缺 courseId/classId 时跳过）。"""
    if not (course_id and class_id):
        LOG.debug("没给 --course-id/--class-id，跳过 preSign 直接提交")
        return 0, ""
    params = {
        "courseId": course_id, "classId": class_id,
        "activePrimaryId": active_id, "activeId": active_id,
        "general": 1, "sys": 1, "ls": 1, "appType": APP_TYPE,
    }
    return _get(sess, URL_PRESIGN, params,
                referer=f"https://mobilelearn.chaoxing.com/newsign/preSign?activeId={active_id}")


def sign_by_active(sess: XxtSession, active_id: str, *, uid: str, fid: str,
                   name: str = "", lat: str = "", lon: str = "",
                   address: str = "") -> tuple[int, str]:
    """位置签到：activeId + 经纬度。不传经纬度时服务端按「不在范围」处理。"""
    params = {
        "activeId": active_id, "uid": uid, "fid": fid, "appType": APP_TYPE,
        "clientip": "", "useragent": "",
        "latitude": lat, "longitude": lon, "address": address,
        "name": name, "ifTiJiao": 1,
    }
    return _get(sess, URL_STUSIGN, params,
                referer=f"https://mobilelearn.chaoxing.com/newsign/preSign?activeId={active_id}")


def sign_by_enc(sess: XxtSession, enc: str, *, uid: str, fid: str,
                name: str = "") -> tuple[int, str]:
    """二维码签到：扫出来的 enc（32 位）+ 姓名。"""
    params = {"enc": enc, "name": name, "uid": uid, "fid": fid,
              "appType": APP_TYPE, "clientip": "", "useragent": ""}
    return _get(sess, URL_STUSIGN, params,
                referer="https://mobilelearn.chaoxing.com/pc/sign/signCode")


def cmd_sign(args) -> int:
    sess = session_for(args)
    profile = sess.client.fetch_profile()
    uid = str(profile.get("uid") or "")
    fid = str(profile.get("fid") or "")
    name = args.name or (profile.get("name") if profile.get("name") != "?" else "") or ""
    if not uid:
        raise SignRejected("拿不到 uid，无法签到：先跑 `xxsubmit whoami` 看登录态")

    if args.enc:
        if args.course_id or args.class_id:
            presign(sess, args.active_id or "", args.course_id, args.class_id)
        status, text = sign_by_enc(sess, args.enc, uid=uid, fid=fid, name=name)
    else:
        if not args.active_id:
            raise ValueError("位置签到需要 --active-id（签到活动 id）；二维码签到用 --enc")
        status, text = presign(sess, args.active_id, args.course_id, args.class_id)
        LOG.debug(f"preSign → HTTP {status}")
        status, text = sign_by_active(
            sess, args.active_id, uid=uid, fid=fid, name=name,
            lat=args.lat, lon=args.lon, address=args.address)

    body = (text or "").strip()
    if args.json:
        print(json.dumps({"httpStatus": status, "body": body,
                          "ok": _looks_ok(body, status)}, ensure_ascii=False, indent=2))
    else:
        print(f"HTTP {status}")
        print(body[:2000] if body else "（空响应体）")
    if not _looks_ok(body, status):
        raise SignRejected(
            "签到接口没有返回成功标记（活动可能已结束、已签到或不在签到范围）")
    print("✓ 签到成功")
    return 0

# -*- coding: utf-8 -*-
"""命令行入口：argparse 子命令 → 各模块。

退出码：0 成功 / 1 一般错误 / 2 未登录 / 3 触发 9010 反爬 / 130 Ctrl+C。
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import __version__
from .errors import (AntiSpiderRequired, AnswerValidationError, LoginRequired,
                     ParseFailed, ReadOnlyWork, RequestUncertain, SubmissionUncertain,
                     SubmitRejected)
from .models import LOG
from .render import emit_json, kv, pad, table, width
from .status import parse_status

EPILOG = """\
示例：
  xxsubmit status                          # 登录态 / cookie 健康检查
  xxsubmit whoami                          # 姓名/学校/uid
  xxsubmit courses                         # 课程列表
  xxsubmit hw                              # 全部课的未交作业
  xxsubmit hw 三维建模技术实验              # 这门课的未交作业
  xxsubmit hw list 三维建模技术实验 --all    # 这门课的全部作业（含已交）
  xxsubmit hw show 三维建模技术实验 1        # 作业详情
  xxsubmit hw probe 三维建模技术实验 1       # 只抓作答页，打印隐藏字段/题目/上传凭据
  xxsubmit hw upload shot.png              # 上传附件，拿 objectid 与嵌入 HTML
  xxsubmit hw submit 三维建模技术实验 1 --text "答案" --dry-run
  xxsubmit hw submit 三维建模技术实验 1 --text-file ans.html --attach a.png --temp-save
  xxsubmit hw submit 某课 1 --choice 123456=A --choice 123457=A,C --dry-run
  xxsubmit hw submit 某课 1 --blank 123458.1=main --blank 123458.2=argv --dry-run
  xxsubmit hw submit 某课 1 --auto --answerer ~/answerer.json --dry-run
  xxsubmit hw answer 某课 1 --answerer ~/answerer.json --cache
  xxsubmit hw audio 某课 1                  # 下载作答页中的听力音频
  xxsubmit exam list --course-exam         # 课程内考试
  xxsubmit exam enter --exam-id <id> --course-id <cid> --class-id <cid>
  xxsubmit sign --active-id 1234567 --lat 23.05 --lon 113.39 --address "教学楼"
  xxsubmit sign --enc 0123456789abcdef0123456789abcdef

旧命令仍可用但已废弃：hw-ls/hw-info/probe/upload/submit/answer/audio download
"""


def session_for(args):
    from .nav import session_for as _create_session
    return _create_session(args)


# Module-level lazy wrappers so tests can patch cli.work_items etc.
# without pulling heavy imports at module level.
def work_items(sess, course):
    from .nav import work_items as _impl
    return _impl(sess, course)


def verify_work_status(sess, page=None, course=None, work_url="", work_id=""):
    from .nav import verify_work_status as _impl
    return _impl(sess, page=page, course=course,
                 work_url=work_url, work_id=work_id)


def _module_command(module, name):
    def command(args):
        return getattr(importlib.import_module(module, __package__), name)(args)
    command.__name__ = name
    return command


cmd_answer = _module_command(".answerer", "cmd_answer")
cmd_sign = _module_command(".sign", "cmd_sign")


def _safe_error_message(exc: BaseException) -> str:
    """Keep errors useful without echoing signed URLs or credentials."""
    message = str(exc) or type(exc).__name__
    message = re.sub(r"https?://\S+", "<redacted-url>", message)
    message = re.sub(
        r"""(?ix)(token|enc|cookie|authorization|password|secret|key)["']?
        \s*[:=]\s*(?:["'][^"'\r\n]*["']|[^\r\n,;&]+)""",
        r"\1=<redacted>", message)
    return message[:2000]


def _sensitive(name):
    return bool(re.search(r"(?i)token|cookie|authorization|password|secret|"
                          r"(?:^|_)enc(?:$|_|\d)|enc$|api[_-]?key", str(name)))


def _redacted(value):
    if isinstance(value, dict):
        return {key: "<redacted>" if _sensitive(key) else _redacted(item)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        if len(value) == 2 and isinstance(value[0], str) and _sensitive(value[0]):
            return [value[0], "<redacted>"]
        return [_redacted(item) for item in value]
    if isinstance(value, str) and value.startswith(("https://", "http://")):
        parts = urlsplit(value)
        query = [(key, "<redacted>" if _sensitive(key) else item)
                 for key, item in parse_qsl(parts.query, keep_blank_values=True)]
        return urlunsplit((parts.scheme, parts.netloc, parts.path,
                           urlencode(query), parts.fragment))
    return value


def _emit_cli_error(args, exc: BaseException, *, extra=None) -> int:
    error: dict[str, object] = {"type": type(exc).__name__, "message": _safe_error_message(exc)}
    if isinstance(exc, AnswerValidationError):
        error["issues"] = list(exc.issues)
    if extra:
        error.update(extra)
    if getattr(args, "json", False):
        emit_json({"ok": False, "error": error})
    else:
        LOG.error(str(error["message"]))
    if isinstance(exc, LoginRequired):
        return 2
    if isinstance(exc, AntiSpiderRequired):
        return 3
    return 1


class CliUsageError(ValueError):
    pass


class CliArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise CliUsageError(message)


def _add_work_selector(parser, *, course_required=False):
    parser.add_argument("course", nargs=None if course_required else "?",
                        default="" if not course_required else None,
                        help="课程名（可用 --course-id/--class-id 精确选择）")
    parser.add_argument("index", nargs=None if course_required else "?", type=int,
                        default=None, help="作业序号（旧用法；优先使用 --work-id）")
    parser.add_argument("--work-id", default="", help="稳定的作业 ID")
    parser.add_argument("--title", default="", help="作业标题或标题片段")
    parser.add_argument("--course-id", default="", help="课程 ID")
    parser.add_argument("--class-id", default="", help="班级 ID")


def _selected_page(sess, args):
    """Resolve a work by stable selectors, then fetch its answer page once."""
    from .nav import resolve_work
    course, item = resolve_work(
        sess, getattr(args, "course", "") or "",
        course_id=getattr(args, "course_id", "") or "",
        class_id=getattr(args, "class_id", "") or "",
        work_id=getattr(args, "work_id", "") or "",
        title=getattr(args, "title", "") or "",
        index=getattr(args, "index", None) or None,
    )
    url, html = sess.open_work(item["url"])
    from .pages import parse_dowork
    return course, item, parse_dowork(html, url)


def _selected_page_retry(sess, args, attempts: int = 2):
    """作答页解析失败是瞬时态（反爬拦截页/页面改版），重取一次；
    只读态（ReadOnlyWork）是永久态，直接上抛不重试。"""
    for attempt in range(1, attempts + 1):
        try:
            return _selected_page(sess, args)
        except ParseFailed as exc:
            if attempt == attempts:
                raise
            LOG.warn(f"{exc}；重取一次作答页")
    raise ParseFailed("作答页解析失败")  # 不可达：上面要么 return 要么 raise


# ---------------------------------------------------------------- 子命令

def cmd_status(args) -> int:
    from .session import XxtSession
    sess = XxtSession(timeout=getattr(args, "timeout", 30.0))
    client = sess.client
    cookie_age_h = None
    if os.path.exists(client.cookie_file):
        cookie_age_h = round((time.time() - os.path.getmtime(client.cookie_file)) / 3600, 1)
    msg = sess.ensure_login()
    profile = {}
    try:
        profile = client.fetch_profile()
    except Exception as exc:  # 资料页解析失败不影响登录态结论
        LOG.debug(f"fetch_profile 失败：{exc}")
    data = {
        "loggedIn": True,
        "message": msg,
        "name": profile.get("name", ""),
        "school": profile.get("school", ""),
        "uid": profile.get("uid", ""),
        "configDir": client.config_dir,
        "cookieFile": client.cookie_file,
        "cookieAgeHours": cookie_age_h,
    }
    if args.json:
        emit_json(data)
        return 0
    print(kv([
        ("登录态", f"有效（{msg}）"),
        ("账号", f"{data['name'] or '?'} / {data['school'] or '?'}"),
        ("uid", data["uid"] or "?"),
        ("凭据目录", data["configDir"]),
        ("cookie", client.cookie_file),
        ("cookie 写入", f"{cookie_age_h} 小时前" if cookie_age_h is not None else "无"),
    ]))
    return 0


def cmd_courses(args) -> int:
    sess = session_for(args)
    rows = sess.client.fetch_courses()
    _remember_completion(courses=rows)
    if args.json:
        emit_json([{k: c.get(k) for k in ("name", "teacher", "courseid", "clazzid", "cpi")}
                    for c in rows])
        return 0
    if args.all:
        print(table(["#", "课程", "教师", "courseid", "clazzid", "cpi"],
                     [[i + 1, c["name"], c.get("teacher") or "-", c["courseid"],
                       c["clazzid"], c["cpi"]] for i, c in enumerate(rows)]))
    else:
        print(table(["#", "课程", "教师"],
                     [[i + 1, c["name"], c.get("teacher") or "-"]
                      for i, c in enumerate(rows)]))
    print(f"\n共 {len(rows)} 门课（--all 显示 courseid/clazzid/cpi）")
    return 0


def _remember_completion(**values):
    from .completion import update_cache
    try:
        update_cache(**values)
    except OSError:
        LOG.debug("补全缓存未写入，不影响查询结果")


def _collect_homework(args):
    from .nav import resolve_course, work_id_of
    sess = session_for(args)
    if args.course or args.course_id or args.class_id:
        courses = [resolve_course(sess, args.course, args.course_id, args.class_id)]
    else:
        courses = sess.client.fetch_courses()
        LOG.step(f"扫描 {len(courses)} 门课的作业列表")
    rows, failed = [], []
    for i, course in enumerate(courses):
        if i and len(courses) > 1:
            time.sleep(0.5)
        try:
            items = work_items(sess, course)
        except AntiSpiderRequired:
            raise
        except RuntimeError as exc:
            failed.append({"course": course.get("name", ""), "type": type(exc).__name__})
            continue
        for position, item in enumerate(items, 1):
            if args.work_id and work_id_of(item) != args.work_id:
                continue
            if args.title and args.title not in item.get("title", ""):
                continue
            if args.index is not None and args.index != position:
                continue
            # 状态语义：只有「未交」（PENDING）进列表；--all 才带上已交/已批阅
            if args.all or parse_status(item.get("status")).is_open:
                rows.append({
                    "course": course.get("name", ""), "courseId": course.get("courseid", ""),
                    "classId": course.get("clazzid", ""), "workId": work_id_of(item),
                    "index": position, "title": item.get("title", ""),
                    "status": item.get("status", ""),
                })
    _remember_completion(courses=courses, homework=rows)
    if courses and len(failed) == len(courses):
        raise RuntimeError("所有课程的作业查询均失败，无法判断是否有未交作业")
    return rows, failed


def _hw_list(args) -> int:
    rows, failed = _collect_homework(args)
    if failed:
        LOG.warn(f"{len(failed)} 门课的作业查询失败，当前列表不完整")
    if args.json:
        if args.legacy_hw and not failed:
            emit_json(rows)
        else:
            emit_json({"ok": not failed, "complete": not failed, "items": rows,
                       "failedCourses": failed})
        return 1 if failed else 0
    if not rows:
        print("已成功查询的课程没有匹配作业" if failed else "没有匹配的作业 ✓")
    else:
        print(table(["课程", "序号", "work-id", "作业", "状态"],
                    [[r[k] for k in ("course", "index", "workId", "title", "status")]
                     for r in rows]))
        print(f"\n共 {len(rows)} 份作业（优先使用 work-id 选择）")
    return 1 if failed else 0


def _hw_show(args) -> int:
    from .nav import resolve_work, work_detail, work_id_of
    sess = session_for(args)
    course, item = resolve_work(
        sess, args.course or "", course_id=args.course_id, class_id=args.class_id,
        work_id=args.work_id, title=args.title, index=args.index)
    target_id = work_id_of(item)
    detail = work_detail(sess, course, None if target_id else item["index"],
                         work_id=target_id)
    detail.update({
        "course": course.get("name", ""),
        "courseId": course.get("courseid", ""),
        "classId": course.get("clazzid", ""),
        "workId": work_id_of(item),
        "title": detail.get("title") or item.get("title", ""),
    })
    if args.json:
        emit_json(detail)
        return 0
    print(kv([
        ("课程", detail["course"]),
        ("作业", detail.get("title") or "?"),
        ("work-id", detail.get("workId") or "?"),
        ("序号", detail.get("index")),
        ("状态", detail.get("status") or "?"),
        ("题量", detail.get("question_count") if detail.get("question_count") is not None else "?"),
        ("满分", detail.get("full_score") if detail.get("full_score") is not None else "?"),
        ("得分", detail.get("score") if detail.get("score") is not None else "-"),
    ]))
    return 0


def _hw_export(args) -> int:
    rows, failed = _collect_homework(args)
    payload = {"ok": not failed, "complete": not failed, "count": len(rows),
               "items": rows, "failedCourses": failed}
    path = None
    if args.out:
        path = Path(args.out).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.json or not args.out:
        emit_json(payload)
    elif path:
        print(f"已导出 {len(rows)} 份作业到 {path}")
    return 1 if failed else 0


def _deprecated(old_name, new_name, fn):
    """Wrap a legacy command handler: warn + forward."""
    def wrapper(args):
        LOG.warn(f"「{old_name}」已废弃，请用「{new_name}」")
        return fn(args)
    return wrapper


def cmd_hw_ls_alias(args) -> int:
    """hw-ls → hw list --all（含已交）"""
    args.all = True
    return _hw_list(args)


_HW_ACTIONS = {"list", "show", "export", "submit", "probe", "answer", "audio", "upload"}


def cmd_hw(args) -> int:
    """Unified homework command: hw [ACTION] [COURSE] [INDEX] [FILES...]"""
    parts = list(getattr(args, "parts", []) or [])
    action = "list"
    if parts and parts[0] in _HW_ACTIONS:
        action = parts.pop(0)
    args.legacy_hw = action == "list" and not parts
    if action == "upload":
        # upload: all remaining parts are file paths, not course/index
        args.files = parts
    else:
        # consume course from parts
        if parts and not getattr(args, "course", ""):
            args.course = parts.pop(0)
        # consume index from parts
        if parts and getattr(args, "index", None) is None and parts[0].isdigit():
            args.index = int(parts.pop(0))
        if parts:
            raise ValueError("hw 命令有未识别的位置参数：" + " ".join(parts))
    # dispatch
    if action == "list":
        return _hw_list(args)
    if action == "show":
        return _hw_show(args)
    if action == "export":
        return _hw_export(args)
    if action == "submit":
        return cmd_submit(args)
    if action == "probe":
        return cmd_probe(args)
    if action == "answer":
        if not getattr(args, "answerer", ""):
            raise ValueError("hw answer needs --answerer")
        return cmd_answer(args)
    if action == "audio":
        return cmd_audio_download(args)
    if action == "upload":
        return cmd_upload(args)
    raise ValueError(f"unrecognized hw action: {action}")


def cmd_hw_info(args) -> int:
    return _hw_show(args)


def cmd_probe(args) -> int:
    from .nav import work_id_of
    from .pages import describe
    sess = session_for(args)
    if getattr(args, 'all', False):
        return _probe_all(sess, args)
    course, item, page = _selected_page(sess, args)
    data = _redacted(describe(page))
    if args.save_html:
        path = Path(args.save_html).expanduser()
        path.write_text(page.raw_html, encoding="utf-8")
        LOG.step(f"作答页 HTML 已存到 {path}")
    if args.json:
        emit_json(data)
        return 0
    print(kv([
        ("作答页", _redacted(page.url)),
        ("作业", page.title or "?"),
        ("work-id", work_id_of(item) or page.work_id or "?"),
        ("提交接口", _redacted(page.action_url)),
        ("courseId / classId", f"{page.course_id} / {page.class_id}"),
        ("workId / answerId", f"{page.work_id} / {page.answer_id}"),
        ("standardEnc", "<redacted>"),
        ("enc_work", "<redacted>"),
        ("totalQuestionNum", page.total_question_num),
    ]))
    print("\n表单字段（name=value，共 %d 个）：" % len(page.form_fields))
    w = max(width(k) for k, _ in page.form_fields)
    for name, value in page.form_fields:
        print(f"  {pad(name, w)} = {'<redacted>' if _sensitive(name) else value}")
    print("\n上传凭据：")
    print(kv([
        ("endpoint", page.upload.endpoint),
        ("enc2", "<redacted>"),
        ("t", page.upload.timestamp),
        ("uid", page.upload.user_id),
        ("uploadtype", page.upload.upload_type),
    ]))
    print(f"\n题目（{len(page.questions)} 道）：")
    for q in page.questions:
        print(f"  [{q.number}] qid={q.qid} answertype={q.answer_type} "
              f"{q.type_name}  {q.stem_text[:60]}")
        for letter, text in q.options:
            print(f"        {letter or '·'}. {text[:50]}")
    return 0


def _probe_all(sess, args) -> int:
    """批量 probe：扫描所有课程的未交作业，输出每份的 requirements。"""
    from .nav import work_id_of
    from .pages import describe, parse_dowork
    # work_items/parse_dowork/describe 已在顶层 import

    results = []
    for course in sess.client.fetch_courses():
        try:
            items = work_items(sess, course)
        except Exception as exc:
            LOG.warn(f"{course.get('name', '?')} 作业列表拉取失败：{exc}")
            continue
        for item in items:
            # 只扫还能作答的作业：已交/已批阅/已评分 都不再产出 requirements
            if not parse_status(item.get("status")).is_open:
                continue
            try:
                url, html = sess.open_work(item["url"])
                page = parse_dowork(html, url)
                data = describe(page)
                results.append({
                    "course": course.get("name", "?"),
                    "courseId": course.get("courseid", ""),
                    "workId": work_id_of(item) or page.work_id,
                    "title": item.get("title") or page.title,
                    "status": item.get("status", ""),
                    "requirements": data["requirements"],
                    "url": url,
                })
            except Exception as exc:
                results.append({
                    "course": course.get("name", "?"),
                    "workId": work_id_of(item),
                    "title": item.get("title", "?"),
                    "status": item.get("status", ""),
                    "error": str(exc),
                })
    if args.json:
        emit_json({"ok": True, "count": len(results), "items": results})
    else:
        print(f"共 {len(results)} 份未交作业\n")
        for r in results:
            if "error" in r:
                print(f"✗ {r['course']} / {r['title']}: {r['error']}")
                continue
            req = r["requirements"]
            marks = []
            if req["hasAudio"]:
                marks.append(f"音频×{len(req['audioQuestions'])}")
            if req["hasComposite"]:
                marks.append(f"复合×{len(req['compositeQuestions'])}")
            if req["hasAttachments"]:
                marks.append("需附件")
            mark_str = " [" + ", ".join(marks) + "]" if marks else ""
            print(f"  {r['course']} / {r['title']} ({r['status']}){mark_str}")
            print(f"    {req['totalQuestions']}题: {req['textQuestions']}简答 {req['choiceQuestions']}客观")
    return 0


def cmd_upload(args) -> int:
    from .nav import context_page
    from .upload import upload_files
    paths = list(args.files)
    if args.stdin:
        paths += [line.strip() for line in sys.stdin if line.strip()]
    if not paths:
        raise ValueError("没有要上传的文件：给文件名参数或 --stdin")
    sess = session_for(args)
    if args.work_id or args.title or args.course_id or args.class_id:
        _, _, page = _selected_page(sess, args)
    else:
        page = context_page(sess, args.course, args.index)
    results = upload_files(sess, page.upload, paths)
    if args.json:
        emit_json([{"file": r.original, "objectid": r.objectid,
                     "objectIdEnc": r.object_id_enc, "url": r.url,
                     "size": r.size, "fileType": r.file_type,
                     "image": r.is_image, "embed": r.embed_html} for r in results])
        return 0
    for r in results:
        print(f"{r.original}  ({r.size} 字节, {r.file_type or '?'})")
        print(f"  objectid : {r.objectid}")
        print(f"  url      : {r.url or '-'}")
        print(f"  embed    : {r.embed_html}")
    return 0


def cmd_submit(args) -> int:
    from .nav import work_id_of
    from .submit import (MODE_SUBMIT, MODE_TEMP_SAVE, assemble_answers,
                         extract_saved_answers, pending_answers, submit_work)
    sess = session_for(args)
    course, item, page = _selected_page_retry(sess, args)
    LOG.step("题目：" + "、".join(f"{q.qid}({q.type_name or q.answer_type})"
                                  for q in page.questions))
    resumed: dict = {}
    if getattr(args, 'resume', False):
        # 两处恢复源：本地 pending 计划（上次不确定提交时落盘的答案）+ 页面暂存。
        # 页面暂存比本地计划新，同 qid 以页面为准；命令行参数再覆盖两者。
        # extract_saved_answers/pending_answers 已在顶层 import
        resumed = pending_answers(page)
        if resumed:
            LOG.step(f"从 pending 计划恢复 {len(resumed)} 道题的答案")
        saved_answers = extract_saved_answers(page)
        if saved_answers:
            LOG.step(f"从暂存恢复 {len(saved_answers)} 道题的答案")
            resumed.update(saved_answers)
    answerer = None
    if args.auto:
        if not args.answerer:
            raise ValueError("--auto 需要 --answerer <题库配置.json>")
        from .answerer import load_answerers

        answerer = load_answerers(args.answerer, use_cache=args.cache)
    answers = assemble_answers(sess, page, text=args.text, text_file=args.text_file,
                               attachments=args.attach, answer_json=args.answer_json,
                               choices=args.choice, blanks=args.blank,
                               answerer=answerer, dry_run=args.dry_run,
                               base=resumed)
    mode = MODE_TEMP_SAVE if args.temp_save else MODE_SUBMIT
    try:
        plan = submit_work(sess, page, answers, mode=mode, dry_run=args.dry_run)
    except SubmissionUncertain as exc:
        verification = verify_work_status(
            sess, page=page, course=course, work_url=item.get("url") or page.url,
            work_id=work_id_of(item) or page.work_id)
        if args.json:
            emit_json({"ok": False, "error": {
                "type": type(exc).__name__,
                "message": _safe_error_message(exc),
                "submissionState": verification,
            }})
        else:
            print("提交响应不确定，已停止自动重发。")
            print("只读回读已确认提交。" if verification.get("confirmedSubmitted")
                  else "只读回读尚未确认提交，请核对平台状态。")
            print(json.dumps(verification, ensure_ascii=False, indent=2))
        return 1
    if args.json:
        if not args.dry_run and mode == MODE_SUBMIT:
            plan["submissionState"] = verify_work_status(
                sess, page=page, course=course, work_url=item.get("url") or page.url,
                work_id=work_id_of(item) or page.work_id)
        plan["ok"] = True
        emit_json(_redacted(plan))
        return 0
    if args.dry_run:
        print(f"[dry-run] {'暂存' if mode == MODE_TEMP_SAVE else '提交'}，未发送请求")
        print(f"POST {_redacted(plan['url'])}")
        print(f"\n字段（{len(plan['fields'])} 个）：")
        w = max(width(k) for k, _ in plan["fields"])
        for name, value in plan["fields"]:
            print(f"  {pad(name, w)} = {'<redacted>' if _sensitive(name) else value}")
        for issue in plan.get("validationIssues", []):
            print(f"! {issue}")
        for qid, paths in plan.get("plannedAttachments", {}).items():
            print(f"  计划附件 qid={qid}: " + ", ".join(paths))
        return 0
    if not args.dry_run and mode == MODE_SUBMIT:
        plan["submissionState"] = verify_work_status(
            sess, page=page, course=course, work_url=item.get("url") or page.url,
            work_id=work_id_of(item) or page.work_id)
    resp = plan.get("response") or {}
    print(f"✓ {'已暂存' if mode == MODE_TEMP_SAVE else '已提交'}："
          f"{resp.get('msg') or resp.get('message') or '接口返回 status=true'}")
    if mode == MODE_SUBMIT:
        state = plan.get("submissionState", {})
        print(f"状态回读：{state.get('state', 'unknown')}"
              + (f"，得分 {state.get('score')}" if state.get("score") is not None else ""))
    if LOG.verbose:
        print(json.dumps(resp, ensure_ascii=False, indent=2))
    return 0


def cmd_doctor(args) -> int:
    from .doctor import diagnose

    result = diagnose(online=args.online, cache_dir=args.cache_dir or None)
    if args.json:
        emit_json(result)
        return 0 if result["ok"] else 1
    for check in result["checks"]:
        mark = "✓" if check["ok"] else ("!" if not check["required"] else "✗")
        print(f"{mark} {check['name']}: {check['detail']}")
    return 0 if result["ok"] else 1


def cmd_completion(args) -> int:
    from .completion import powershell_script

    if args.shell != "powershell":
        raise ValueError("目前只支持 completion powershell")
    print(powershell_script(args.executable))
    return 0


def cmd_internal_complete(args) -> int:
    from .completion import complete

    if not args.stdin:
        raise ValueError("__complete 只接受 --stdin")
    raw = sys.stdin.read()
    words = json.loads(raw)
    if not isinstance(words, list):
        raise ValueError("补全输入必须是 JSON 数组")
    values = complete(build_parser(), words, args.cache or None)
    sys.stdout.write(json.dumps(values, ensure_ascii=False) + "\n")
    return 0


def _parse_only(values):
    numbers = set()
    for value in values or []:
        for part in str(value).split(","):
            if part.strip():
                number = int(part)
                if number < 1:
                    raise ValueError("--only 只能使用正整数音频编号")
                numbers.add(number)
    return sorted(numbers) if numbers else None


def cmd_audio_download(args) -> int:
    from .audio import default_cache_dir, download_audio
    from .nav import work_id_of

    sess = session_for(args)
    course, item, page = _selected_page(sess, args)
    output_dir = Path(args.output_dir or
                      (default_cache_dir() / "audio" / (work_id_of(item) or page.work_id or "work")))
    files = download_audio(sess, page, output_dir)
    manifest_path = Path(args.manifest or (output_dir / "manifest.json"))
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schemaVersion": 1,
        "course": {"name": course.get("name", ""), "courseId": course.get("courseid", ""),
                   "classId": course.get("clazzid", "")},
        "work": {"workId": work_id_of(item) or page.work_id, "title": page.title or item.get("title", "")},
        "audio": files,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    result = {"ok": True, "manifest": str(manifest_path), "audio": files}
    if args.json:
        emit_json(result)
    else:
        print(f"已下载 {len(files)} 段音频")
        print(f"清单：{manifest_path}")
        for row in files:
            print(f"  {row['number']:02d}  {row['path']}  ({row['bytes']} bytes)")
    return 0


def cmd_audio_transcribe(args) -> int:
    from .audio import transcribe_manifest

    result = transcribe_manifest(
        args.manifest, output_dir=args.output_dir or None, profile=args.profile,
        model=args.model or None, threads=args.threads, beam_size=args.beam_size,
        only=_parse_only(args.only), force=args.force, cache_dir=args.cache_dir or None)
    if args.json:
        emit_json({"ok": True, **result})
    else:
        print(f"已处理 {result['processed']} 段，命中缓存 {result['cached']} 段")
        for row in result["results"]:
            print(f"  {row['audio']['number']:02d}  {'缓存' if row.get('cached') else '新转写'}"
                  f"  {row['path']}")
    return 0


# ---------------------------------------------------------------- 参数解析

def _add_submit_options(parser):
    parser.add_argument("--text", default="", help="简答题正文（纯文本自动转 <p>，HTML 原样）")
    parser.add_argument("--text-file", default="", help="从文件读正文（UTF-8）")
    parser.add_argument("--attach", action="append", default=[], metavar="FILE",
                        help="附件，可重复；dry-run 只记录计划，不上传")
    parser.add_argument("--answer-json", default="", metavar="JSON|PATH",
                        help='内联 JSON 或文件：{"qid": {"type": 0, "answer": "A"}}')
    parser.add_argument("--choice", action="append", default=[], metavar="QID=A[,B]",
                        help="客观题：qid=选项字母或选项文本，可重复")
    parser.add_argument("--blank", action="append", default=[], metavar="QID[.N]=答案",
                        help="填空题：qid=答案；多空用 qid.1= / qid.2=")
    parser.add_argument("--auto", action="store_true", help="逐题查题库填答案（需 --answerer）")
    parser.add_argument("--answerer", default="", metavar="CFG",
                        help="题库配置（OCS AnswererWrapper JSON）")
    parser.add_argument("--cache", action="store_true",
                        help="用本地题库缓存（~/.xxsubmit/answer_cache.json）")
    parser.add_argument("--temp-save", action="store_true", help="走暂存（pyFlag=1）")
    parser.add_argument("--resume", action="store_true", help="从暂存恢复：读已保存答案作基底，新答案覆盖")
    parser.add_argument("--dry-run", action="store_true", help="只构造 payload，不发送或上传附件")
    parser.add_argument("--json", action="store_true", help="输出 JSON")


def build_parser() -> argparse.ArgumentParser:
    common = CliArgumentParser(add_help=False)
    common.add_argument("-v", "--verbose", action="store_true",
                        default=argparse.SUPPRESS, help="打印调试细节")
    common.add_argument("-q", "--quiet", action="store_true",
                        default=argparse.SUPPRESS, help="只输出错误")
    common.add_argument("--timeout", type=float, default=argparse.SUPPRESS,
                        help="单请求超时秒数（默认 30）")

    p = CliArgumentParser(
        prog="xxsubmit", description="学习通（超星）作业提交 CLI",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common])
    p.add_argument("-V", "--version", action="version",
                   version=f"xxsubmit {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("doctor", help="检查 Python、依赖、FFmpeg 和缓存目录", parents=[common])
    s.add_argument("--online", action="store_true", help="额外检查登录态（默认离线）")
    s.add_argument("--cache-dir", default="", help="音频/模型缓存目录")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_doctor)

    s = sub.add_parser("completion", help="生成 Shell 补全脚本", parents=[common])
    s.add_argument("shell", choices=["powershell"], help="Shell 类型")
    s.add_argument("--executable", default="xxsubmit", help="可执行命令名")
    s.set_defaults(fn=cmd_completion)

    s = sub.add_parser("__complete", parents=[common])
    s.add_argument("--stdin", action="store_true", help=argparse.SUPPRESS)
    s.add_argument("--cache", default="", help=argparse.SUPPRESS)
    s.set_defaults(fn=cmd_internal_complete)

    s = sub.add_parser("audio", help="听力音频：download(deprecated→hw audio)/transcribe",
                       parents=[common])
    audio_sub = s.add_subparsers(dest="audio_cmd", required=True)
    # audio download: deprecated alias → hw audio
    d = audio_sub.add_parser("download",
                             help="(deprecated) 下载作答页音频 → hw audio",
                             parents=[common])
    _add_work_selector(d)
    d.add_argument("--output-dir", default="", help="音频输出目录")
    d.add_argument("--manifest", default="", help="manifest.json 输出路径")
    d.add_argument("--json", action="store_true", help="输出 JSON")
    d.set_defaults(fn=_deprecated("audio download", "hw audio", cmd_audio_download))
    t = audio_sub.add_parser("transcribe", help="转写 manifest 中的音频", parents=[common])
    t.add_argument("manifest", help="audio download 生成的 manifest.json")
    t.add_argument("--output-dir", default="", help="转写结果目录（默认 manifest 所在目录）")
    t.add_argument("--profile", choices=["low-memory", "accurate"], default="low-memory")
    t.add_argument("--model", default="", help="本地 faster-whisper 模型名或目录")
    t.add_argument("--threads", type=int, default=None, help="CPU 线程数")
    t.add_argument("--beam-size", type=int, default=5, help="beam size")
    t.add_argument("--only", action="append", default=[], metavar="N[,M]", help="只转写指定编号")
    t.add_argument("--force", action="store_true", help="忽略已有转写缓存")
    t.add_argument("--cache-dir", default="", help="模型/临时缓存目录")
    t.add_argument("--json", action="store_true", help="输出 JSON")
    t.set_defaults(fn=cmd_audio_transcribe)

    s = sub.add_parser("status", help="登录态 / cookie 健康检查", parents=[common])
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("courses", help="课程列表", parents=[common])
    s.add_argument("--all", action="store_true", help="显示 courseid/clazzid/cpi")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_courses)

    # hw-ls: deprecated alias → hw list --all（含已交）
    s = sub.add_parser("hw-ls", help="(deprecated) 单门课作业全量列表 → hw list --all",
                       parents=[common])
    s.add_argument("course", help="课名关键词", nargs="?")
    s.add_argument("--course-id", dest="course_id", help="课程 ID")
    s.add_argument("--class-id", dest="class_id", help="班级 ID")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_deprecated("hw-ls", "hw list --all", cmd_hw_ls_alias))

    s = sub.add_parser("whoami", help="当前账号：姓名/学校/uid", parents=[common])
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_module_command(".readside", "cmd_whoami"))

    s = sub.add_parser("today", help="今天的课表", parents=[common])
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_module_command(".readside", "cmd_today"))

    s = sub.add_parser("next", help="接下来的课（全学期课表推算）", parents=[common])
    s.add_argument("--limit", type=int, default=3, help="列出几节（默认 3）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_module_command(".readside", "cmd_next"))

    s = sub.add_parser("week", help="某一周的课表", parents=[common])
    s.add_argument("--week", type=int, default=0, help="周次（默认当前周）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_module_command(".readside", "cmd_week"))

    s = sub.add_parser("ics", help="导出全学期课表 .ics", parents=[common])
    s.add_argument("--out", default="", help="输出文件（默认 ./课表.ics）")
    s.add_argument("--name", default="", help="日历名称")
    s.set_defaults(fn=_module_command(".readside", "cmd_ics"))

    s = sub.add_parser("exam", help="考试：列表 / 进入 / 查看题目 / 提交", parents=[common])
    exam_sub = s.add_subparsers(dest="exam_cmd", required=True)
    t = exam_sub.add_parser("list", help="考试列表（考试中心 + 课程内）", parents=[common])
    t.add_argument("--json", action="store_true", help="输出 JSON")
    t.add_argument("--course-exam", action="store_true",
                   help="从通知中心扫课程内考试（intoexamorwork），不进考试中心")
    t.set_defaults(fn=_module_command(".readside", "cmd_exam"))
    t = exam_sub.add_parser("enter", help="启动浏览器进考试：注入 cookie → 开 intoexamorwork → 等滑块 → 抓页面数据", parents=[common])
    t.add_argument("--exam-id", required=True, help="考试 ID（exam list --course-exam 查）")
    t.add_argument("--course-id", required=True, help="课程 ID")
    t.add_argument("--class-id", required=True, help="班级 ID")
    t.add_argument("--browser", default="",
                   help="浏览器路径（默认自动检测 Chrome/Edge/Brave/Firefox）")
    t.add_argument("--port", type=int, default=9222, help="CDP 调试端口（默认 9222）")
    t.add_argument("--wait", type=float, default=300, help="等滑块+进考试页超时秒数（默认 300）")
    t.add_argument("--out", default="", help="抓到的页面数据存到哪（默认 .tmp_pages/exam-<id>.json）")
    t.add_argument("--json", action="store_true", help="输出 JSON")
    t.set_defaults(fn=_module_command(".exam", "cmd_exam_enter"))
    t = exam_sub.add_parser("show", help="查看已抓到的考试题目", parents=[common])
    t.add_argument("--exam-id", required=True, help="考试 ID")
    t.add_argument("--data", default="", help="exam enter 存的 JSON 文件（默认 .tmp_pages/exam-<id>.json）")
    t.add_argument("--json", action="store_true", help="输出 JSON")
    t.set_defaults(fn=_module_command(".exam", "cmd_exam_show"))
    t = exam_sub.add_parser("submit", help="把答案写回浏览器里的考试页", parents=[common])
    t.add_argument("--exam-id", required=True, help="考试 ID")
    t.add_argument("--port", type=int, default=9222, help="CDP 调试端口（默认 9222）")
    t.add_argument("--choice", action="append", default=[],
                   help="选择题：--choice qid=A 或 --choice qid=A,B,C")
    t.add_argument("--temp-save", action="store_true", help="暂存（不点交卷）")
    t.add_argument("--json", action="store_true", help="输出 JSON")
    t.set_defaults(fn=_module_command(".exam", "cmd_exam_submit"))

    s = sub.add_parser("notice", help="通知中心", parents=[common])
    s.add_argument("--limit", type=int, default=20, help="条数（默认 20）")
    s.add_argument("--unread", action="store_true", help="只看未读")
    s.add_argument("--keyword", default="", help="标题/正文关键词（客户端过滤）")
    s.add_argument("--content", action="store_true", help="附上通知正文")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_module_command(".readside", "cmd_notice"))

    s = sub.add_parser("progress", help="各课章节任务点进度", parents=[common])
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_module_command(".readside", "cmd_progress"))

    s = sub.add_parser("chapters", help="单门课的章节任务点明细", parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_module_command(".readside", "cmd_chapters"))

    s = sub.add_parser("materials", help="课程资料区列表", parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("--search", default="", metavar="KW", help="按文件名关键词递归搜")
    s.add_argument("--folder", type=int, default=0, help="下钻的文件夹 data_id")
    s.add_argument("--folder-enc", default="", help="配合 --folder 的 enc")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_module_command(".readside", "cmd_materials"))

    s = sub.add_parser("download", help="下载课程资料（默认 ./downloads/<课名>/）",
                       parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("--search", default="", metavar="KW", help="按文件名关键词递归找")
    s.add_argument("--all", action="store_true", help="下全部匹配项（默认只下第一个）")
    s.add_argument("--out", default="", help="保存目录")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_module_command(".readside", "cmd_download"))

    s = sub.add_parser("pan", help="个人云盘列表", parents=[common])
    s.add_argument("--folder", default="", help="文件夹 id（默认根目录）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_module_command(".readside", "cmd_pan"))

    s = sub.add_parser("hw", help="作业：list/show/export/submit/probe/answer/audio/upload",
                       parents=[common])
    s.add_argument("parts", nargs="*",
                   help="list/show/export/submit/probe/answer/audio/upload、课名和旧式序号")
    s.add_argument("--course", default="", help="课程名关键词")
    s.add_argument("--work-id", default="", help="稳定的作业 ID")
    s.add_argument("--title", default="", help="作业标题或标题片段")
    s.add_argument("--course-id", default="", help="课程 ID")
    s.add_argument("--class-id", default="", help="班级 ID")
    s.add_argument("--index", type=int, default=None, help="作业序号")
    s.add_argument("--all", action="store_true", help="list/export 时包含已交作业")
    s.add_argument("--out", default="", help="export 输出 JSON 文件")
    # probe
    s.add_argument("--save-html", default="", help="把作答页 HTML 存到指定文件")
    # audio download
    s.add_argument("--output-dir", default="", help="音频输出目录")
    s.add_argument("--manifest", default="", help="manifest.json 输出路径")
    # upload（文件走 parts 剩余部分，不用 positional files 避免和 parts 冲突）
    s.add_argument("--stdin", action="store_true", help="从标准输入逐行读文件路径")
    _add_submit_options(s)
    s.set_defaults(fn=cmd_hw)

    # hw-info: deprecated alias → hw show
    s = sub.add_parser("hw-info", help="(deprecated) 作业详情 → hw show", parents=[common])
    _add_work_selector(s)
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_deprecated("hw-info", "hw show", cmd_hw_info))

    # probe: deprecated alias → hw probe
    s = sub.add_parser("probe", help="(deprecated) 抓作答页 → hw probe", parents=[common])
    _add_work_selector(s)
    s.add_argument("--all", action="store_true", help="批量 probe：扫描所有未交作业的需求摘要")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.add_argument("--save-html", default="", help="把作答页 HTML 存到指定文件")
    s.set_defaults(fn=_deprecated("probe", "hw probe", cmd_probe))

    # upload: deprecated alias → hw upload
    s = sub.add_parser("upload", help="(deprecated) 上传附件 → hw upload",
                       parents=[common])
    s.add_argument("files", nargs="*", help="要上传的文件")
    s.add_argument("--stdin", action="store_true", help="从标准输入逐行读文件路径")
    s.add_argument("--course", default="", help="用哪门课的作业取上传凭据（默认自动找未交作业）")
    s.add_argument("--index", type=int, default=0, help="配合 --course 指定作业序号")
    s.add_argument("--work-id", default="", help="稳定的作业 ID")
    s.add_argument("--title", default="", help="作业标题或标题片段")
    s.add_argument("--course-id", default="", help="课程 ID")
    s.add_argument("--class-id", default="", help="班级 ID")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_deprecated("upload", "hw upload", cmd_upload))

    # submit: deprecated alias → hw submit
    s = sub.add_parser("submit", help="(deprecated) 提交作业 → hw submit", parents=[common])
    _add_work_selector(s)
    _add_submit_options(s)
    s.set_defaults(fn=_deprecated("submit", "hw submit", cmd_submit))

    # answer: deprecated alias → hw answer
    s = sub.add_parser("answer", help="(deprecated) 查题库 → hw answer", parents=[common])
    _add_work_selector(s)
    s.add_argument("--answerer", required=True, metavar="CFG",
                   help="题库配置（OCS AnswererWrapper JSON）")
    s.add_argument("--cache", action="store_true",
                   help="用本地题库缓存（~/.xxsubmit/answer_cache.json）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=_deprecated("answer", "hw answer", cmd_answer))

    s = sub.add_parser("sign", help="签到：位置签到（--active-id）或二维码签到（--enc）",
                       parents=[common])
    s.add_argument("--active-id", default="", help="签到活动 id（位置签到）")
    s.add_argument("--enc", default="", help="二维码里的 enc（32 位，二维码签到）")
    s.add_argument("--course-id", default="", help="课程 id（预签用，可选）")
    s.add_argument("--class-id", default="", help="班级 id（预签用，可选）")
    s.add_argument("--lat", default="", help="纬度（位置签到）")
    s.add_argument("--lon", default="", help="经度（位置签到）")
    s.add_argument("--address", default="", help="签到地点文字")
    s.add_argument("--name", default="", help="姓名（默认取账号资料）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_sign)
    return p


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        args = build_parser().parse_args(argv)
    except CliUsageError as exc:
        return _emit_cli_error(argparse.Namespace(json="--json" in argv), exc)
    LOG.verbose = getattr(args, "verbose", False)
    LOG.quiet = getattr(args, "quiet", False)
    try:
        return args.fn(args)
    except (AntiSpiderRequired, LoginRequired, ReadOnlyWork, ParseFailed, SubmitRejected,
            AnswerValidationError, RequestUncertain, ValueError, RuntimeError,
            OSError, ImportError, KeyError, TypeError) as exc:
        return _emit_cli_error(args, exc)
    except KeyboardInterrupt:
        if getattr(args, "json", False):
            emit_json({"ok": False, "error": {"type": "KeyboardInterrupt",
                                              "message": "已中断"}})
        else:
            LOG.error("已中断")
        return 130


if __name__ == "__main__":
    sys.exit(main())

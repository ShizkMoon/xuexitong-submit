# -*- coding: utf-8 -*-
"""命令行入口：argparse 子命令 → 各模块。

退出码：0 成功 / 1 一般错误 / 2 未登录 / 3 触发 9010 反爬 / 130 Ctrl+C。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import __version__, readside
from .answerer import cmd_answer
from .models import LOG
from .nav import (context_page, open_page, resolve_course, session_for,
                  work_detail, work_items)
from .pages import describe
from .render import emit_json, kv, pad, table, width
from .session import AntiSpiderRequired, LoginRequired, WorkNotEditable, XxtSession
from .sign import cmd_sign
from .submit import (MODE_SUBMIT, MODE_TEMP_SAVE, SubmitRejected,
                     assemble_answers, submit_work)
from .upload import upload_files

EPILOG = """\
示例：
  xxsubmit status                          # 登录态 / cookie 健康检查
  xxsubmit whoami                          # 姓名/学校/uid
  xxsubmit courses                         # 课程列表
  xxsubmit hw 三维建模技术实验              # 这门课的未交作业
  xxsubmit hw-ls 三维建模技术实验            # 这门课的全部作业（含已交）
  xxsubmit hw-info 三维建模技术实验 1        # 作业详情
  xxsubmit probe 三维建模技术实验 1          # 只抓作答页，打印隐藏字段/题目/上传凭据
  xxsubmit upload shot.png                 # 上传附件，拿 objectid 与嵌入 HTML
  xxsubmit submit 三维建模技术实验 1 --text "答案" --dry-run
  xxsubmit submit 三维建模技术实验 1 --text-file ans.html --attach a.png --temp-save
  xxsubmit submit 某课 1 --choice 123456=A --choice 123457=A,C --dry-run
  xxsubmit submit 某课 1 --blank 123458.1=main --blank 123458.2=argv --dry-run
  xxsubmit submit 某课 1 --auto --answerer ~/answerer.json --dry-run
  xxsubmit answer 某课 1 --answerer ~/answerer.json --cache
  xxsubmit sign --active-id 1234567 --lat 23.05 --lon 113.39 --address "教学楼"
  xxsubmit sign --enc 0123456789abcdef0123456789abcdef
"""


# ---------------------------------------------------------------- 子命令

def cmd_status(args) -> int:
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


def cmd_hw(args) -> int:
    sess = session_for(args)
    if args.course:
        courses = [resolve_course(sess, args.course)]
    else:
        courses = sess.client.fetch_courses()
        LOG.step(f"扫描 {len(courses)} 门课的作业列表（只列未交）")
    rows, failed = [], []
    for i, course in enumerate(courses):
        if i and not args.course:
            time.sleep(0.5)
        try:
            items = work_items(sess, course)
        except AntiSpiderRequired:
            raise
        except RuntimeError as exc:
            failed.append(course["name"])
            LOG.debug(f"{course['name']}：{exc}")
            continue
        for item in items:
            if item["status"] == "未交":
                rows.append([course["name"], item["index"], item["title"], item["status"]])
    if failed:
        LOG.warn(f"{len(failed)} 门课的作业没拉到（可能未开放作业功能）："
                 + "、".join(failed[:6]))
    if args.json:
        emit_json([{"course": r[0], "index": r[1], "title": r[2], "status": r[3]}
                    for r in rows])
        return 0
    if not rows:
        print("没有未交的作业 ✓")
        return 0
    print(table(["课程", "序号", "作业", "状态"], rows))
    print(f"\n共 {len(rows)} 份未交作业（序号供 submit/hw-info 使用）")
    return 0


def cmd_hw_info(args) -> int:
    sess = session_for(args)
    course = resolve_course(sess, args.course)
    detail = work_detail(sess, course, args.index)
    if args.json:
        emit_json(detail)
        return 0
    print(kv([
        ("课程", course["name"]),
        ("序号", detail.get("index")),
        ("作业", detail.get("title") or "?"),
        ("状态", detail.get("status") or "?"),
        ("题量", detail.get("question_count") if detail.get("question_count") is not None else "?"),
        ("满分", detail.get("full_score") if detail.get("full_score") is not None else "?"),
        ("作答时间", f"{detail.get('start_time') or '?'} 至 {detail.get('deadline') or '?'}"),
        ("得分", detail.get("score") if detail.get("score") is not None else "-"),
    ]))
    return 0


def cmd_probe(args) -> int:
    sess = session_for(args)
    course = resolve_course(sess, args.course)
    page = open_page(sess, course, args.index)
    data = describe(page)
    if args.save_html:
        path = Path(args.save_html).expanduser()
        path.write_text(page.raw_html, encoding="utf-8")
        LOG.step(f"作答页 HTML 已存到 {path}")
    if args.json:
        emit_json(data)
        return 0
    print(kv([
        ("作答页", page.url),
        ("作业", page.title or "?"),
        ("提交接口", page.action_url),
        ("courseId / classId", f"{page.course_id} / {page.class_id}"),
        ("workId / answerId", f"{page.work_id} / {page.answer_id}"),
        ("standardEnc", page.standard_enc),
        ("enc_work", page.enc_work),
        ("totalQuestionNum", page.total_question_num),
    ]))
    print("\n表单字段（name=value，共 %d 个）：" % len(page.form_fields))
    w = max(width(k) for k, _ in page.form_fields)
    for name, value in page.form_fields:
        print(f"  {pad(name, w)} = {value}")
    print("\n上传凭据：")
    print(kv([
        ("endpoint", page.upload.endpoint),
        ("enc2", page.upload.enc),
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


def cmd_upload(args) -> int:
    paths = list(args.files)
    if args.stdin:
        paths += [line.strip() for line in sys.stdin if line.strip()]
    if not paths:
        raise ValueError("没有要上传的文件：给文件名参数或 --stdin")
    sess = session_for(args)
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
    sess = session_for(args)
    course = resolve_course(sess, args.course)
    page = open_page(sess, course, args.index)
    LOG.step("题目：" + "、".join(f"{q.qid}({q.type_name or q.answer_type})"
                                  for q in page.questions))
    answerer = None
    if args.auto:
        if not args.answerer:
            raise ValueError("--auto 需要 --answerer <题库配置.json>")
        from .answerer import load_answerers

        answerer = load_answerers(args.answerer, use_cache=args.cache)
    answers = assemble_answers(sess, page, text=args.text, text_file=args.text_file,
                               attachments=args.attach, answer_json=args.answer_json,
                               choices=args.choice, blanks=args.blank,
                               answerer=answerer)
    mode = MODE_TEMP_SAVE if args.temp_save else MODE_SUBMIT
    plan = submit_work(sess, page, answers, mode=mode, dry_run=args.dry_run)
    if args.json:
        emit_json(plan)
        return 0
    if args.dry_run:
        print(f"[dry-run] {'暂存' if mode == MODE_TEMP_SAVE else '提交'}，未发送请求")
        print(f"POST {plan['url']}")
        print(f"\n字段（{len(plan['fields'])} 个）：")
        w = max(width(k) for k, _ in plan["fields"])
        for name, value in plan["fields"]:
            print(f"  {pad(name, w)} = {value}")
        return 0
    resp = plan.get("response") or {}
    print(f"✓ {'已暂存' if mode == MODE_TEMP_SAVE else '已提交'}："
          f"{resp.get('msg') or resp.get('message') or '接口返回 status=true'}")
    if LOG.verbose:
        print(json.dumps(resp, ensure_ascii=False, indent=2))
    return 0


# ---------------------------------------------------------------- 参数解析

def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-v", "--verbose", action="store_true",
                        default=argparse.SUPPRESS, help="打印调试细节")
    common.add_argument("-q", "--quiet", action="store_true",
                        default=argparse.SUPPRESS, help="只输出错误")
    common.add_argument("--timeout", type=float, default=argparse.SUPPRESS,
                        help="单请求超时秒数（默认 30）")

    p = argparse.ArgumentParser(
        prog="xxsubmit", description="学习通（超星）作业提交 CLI",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common])
    p.add_argument("-V", "--version", action="version",
                   version=f"xxsubmit {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status", help="登录态 / cookie 健康检查", parents=[common])
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("courses", help="课程列表", parents=[common])
    s.add_argument("--all", action="store_true", help="显示 courseid/clazzid/cpi")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_courses)

    s = sub.add_parser("hw-ls", help="单门课作业全量列表（含已交）", parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_hw_ls)

    s = sub.add_parser("whoami", help="当前账号：姓名/学校/uid", parents=[common])
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_whoami)

    s = sub.add_parser("today", help="今天的课表", parents=[common])
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_today)

    s = sub.add_parser("next", help="接下来的课（全学期课表推算）", parents=[common])
    s.add_argument("--limit", type=int, default=3, help="列出几节（默认 3）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_next)

    s = sub.add_parser("week", help="某一周的课表", parents=[common])
    s.add_argument("--week", type=int, default=0, help="周次（默认当前周）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_week)

    s = sub.add_parser("ics", help="导出全学期课表 .ics", parents=[common])
    s.add_argument("--out", default="", help="输出文件（默认 ./课表.ics）")
    s.add_argument("--name", default="", help="日历名称")
    s.set_defaults(fn=readside.cmd_ics)

    s = sub.add_parser("exam", help="考试安排列表", parents=[common])
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_exam)

    s = sub.add_parser("notice", help="通知中心", parents=[common])
    s.add_argument("--limit", type=int, default=20, help="条数（默认 20）")
    s.add_argument("--unread", action="store_true", help="只看未读")
    s.add_argument("--keyword", default="", help="标题/正文关键词（客户端过滤）")
    s.add_argument("--content", action="store_true", help="附上通知正文")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_notice)

    s = sub.add_parser("progress", help="各课章节任务点进度", parents=[common])
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_progress)

    s = sub.add_parser("chapters", help="单门课的章节任务点明细", parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_chapters)

    s = sub.add_parser("materials", help="课程资料区列表", parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("--search", default="", metavar="KW", help="按文件名关键词递归搜")
    s.add_argument("--folder", type=int, default=0, help="下钻的文件夹 data_id")
    s.add_argument("--folder-enc", default="", help="配合 --folder 的 enc")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_materials)

    s = sub.add_parser("download", help="下载课程资料（默认 ./downloads/<课名>/）",
                       parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("--search", default="", metavar="KW", help="按文件名关键词递归找")
    s.add_argument("--all", action="store_true", help="下全部匹配项（默认只下第一个）")
    s.add_argument("--out", default="", help="保存目录")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_download)

    s = sub.add_parser("pan", help="个人云盘列表", parents=[common])
    s.add_argument("--folder", default="", help="文件夹 id（默认根目录）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=readside.cmd_pan)

    s = sub.add_parser("hw", help="未交作业列表（不给课名则扫全部课程）", parents=[common])
    s.add_argument("course", nargs="?", default="", help="课名关键词")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_hw)

    s = sub.add_parser("hw-info", help="作业详情", parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("index", type=int, help="作业序号（从 hw 输出里取）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_hw_info)

    s = sub.add_parser("probe", help="只抓作答页并打印隐藏字段/题目/上传凭据", parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("index", type=int, help="作业序号")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.add_argument("--save-html", default="", help="把作答页 HTML 存到指定文件")
    s.set_defaults(fn=cmd_probe)

    s = sub.add_parser("upload", help="上传附件到 upload-ans，打印 objectid 与嵌入 HTML",
                       parents=[common])
    s.add_argument("files", nargs="*", help="要上传的文件")
    s.add_argument("--stdin", action="store_true", help="从标准输入逐行读文件路径")
    s.add_argument("--course", default="", help="用哪门课的作业取上传凭据（默认自动找未交作业）")
    s.add_argument("--index", type=int, default=0, help="配合 --course 指定作业序号")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_upload)

    s = sub.add_parser("submit", help="提交作业（务必先 --dry-run）", parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("index", type=int, help="作业序号")
    s.add_argument("--text", default="", help="简答题正文（纯文本自动转 <p>，HTML 原样）")
    s.add_argument("--text-file", default="", help="从文件读正文（UTF-8）")
    s.add_argument("--attach", action="append", default=[], metavar="FILE",
                   help="附件，可重复；上传后把 <img>/<a> 拼进答案")
    s.add_argument("--answer-json", default="", metavar="JSON|PATH",
                   help='内联 JSON 或文件：{"qid": {"type": 0, "answer": "A"}}'
                        '（也接受 {"qid": "文本"} 与 {"qid": {"text": ..., "attach": [...]}}）')
    s.add_argument("--choice", action="append", default=[], metavar="QID=A[,B]",
                   help="客观题：qid=选项字母或选项文本，可重复（多选用 A,D）")
    s.add_argument("--blank", action="append", default=[], metavar="QID[.N]=答案",
                   help="填空题：qid=答案；多空用 qid.1= / qid.2=，可重复")
    s.add_argument("--auto", action="store_true", help="逐题查题库填答案（需 --answerer）")
    s.add_argument("--answerer", default="", metavar="CFG",
                   help="题库配置（OCS AnswererWrapper JSON）")
    s.add_argument("--cache", action="store_true",
                   help="用本地题库缓存（~/.xxsubmit/answer_cache.json）")
    s.add_argument("--temp-save", action="store_true", help="走暂存（pyFlag=1），不正式提交")
    s.add_argument("--dry-run", action="store_true", help="只打印构造好的 payload，不发送")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_submit)

    s = sub.add_parser("answer", help="对作业逐题查题库（只看不交）", parents=[common])
    s.add_argument("course", help="课名关键词")
    s.add_argument("index", type=int, help="作业序号")
    s.add_argument("--answerer", required=True, metavar="CFG",
                   help="题库配置（OCS AnswererWrapper JSON）")
    s.add_argument("--cache", action="store_true",
                   help="用本地题库缓存（~/.xxsubmit/answer_cache.json）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s.set_defaults(fn=cmd_answer)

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
    args = build_parser().parse_args(argv)
    LOG.verbose = getattr(args, "verbose", False)
    LOG.quiet = getattr(args, "quiet", False)
    try:
        return args.fn(args)
    except AntiSpiderRequired as exc:
        LOG.error(str(exc))
        return 3
    except LoginRequired as exc:
        LOG.error(str(exc))
        return 2
    except (WorkNotEditable, SubmitRejected, ValueError, RuntimeError,
            FileNotFoundError) as exc:
        LOG.error(str(exc))
        return 1
    except KeyboardInterrupt:
        LOG.error("已中断")
        return 130


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""只读看板：课表、考试、通知、进度、章节、资料、云盘、作业全量列表。

这一层只做「取数 + 排版」：数据全部来自 xuexitong_mcp.client 的既有方法，
本模块不新增任何协议，也不做任何写操作。唯一会落盘的是 ics 与 download。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

from .models import LOG
from .nav import resolve_course, session_for, work_items
from .render import bar, emit_json, kv, table
from .session import (build_ics, expand_weeks, ms_to_date, parse_exam_rows,
                      parse_section_times, pause, sanitize_filename)

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
DEFAULT_DOWNLOAD_DIR = "downloads"


# ---------------------------------------------------------------- 账号

def cmd_whoami(args) -> int:
    sess = session_for(args)
    p = sess.client.fetch_profile()
    if args.json:
        emit_json(p)
        return 0
    print(kv([
        ("姓名", p.get("name") or "?"),
        ("学校", p.get("school") or "?"),
        ("uid", p.get("uid") or "?"),
        ("fid", p.get("fid") or "?"),
        ("学期", f"{p.get('schoolYear') or '?'} 第 {p.get('semester') or '?'} 学期"),
    ]))
    return 0


# ---------------------------------------------------------------- 课表

def _schedule_curriculum(sess) -> dict:
    return sess.client.fetch_schedule()["curriculum"]


def _lesson_time(curriculum: dict, lesson: dict, week: int):
    """(lesson, week) → 起止 datetime；节次/日期数据缺失时返回 None。"""
    first = curriculum.get("firstWeekDate") or curriculum.get("firstWeekDateReal")
    sections = parse_section_times(curriculum.get("lessonTimeConfigArray"))
    if not first or not sections:
        return None
    begin = int(lesson.get("beginNumber") or 1)
    length = int(lesson.get("length") or 1)
    if not 1 <= begin <= len(sections):
        return None
    day = ms_to_date(first) + timedelta(
        days=(week - 1) * 7 + int(lesson.get("dayOfWeek") or 1) - 1)
    start_t = sections[begin - 1][0]
    end_t = sections[min(begin + length - 2, len(sections) - 1)][1]
    return datetime.combine(day, start_t), datetime.combine(day, end_t)


def _lesson_rows(curriculum: dict, lessons: list[dict], week: int) -> list[list]:
    rows = []
    for les in sorted(lessons, key=lambda x: (int(x.get("dayOfWeek") or 1),
                                              int(x.get("beginNumber") or 1))):
        span = _lesson_time(curriculum, les, week)
        clock = f"{span[0]:%H:%M}-{span[1]:%H:%M}" if span else "-"
        begin = int(les.get("beginNumber") or 1)
        length = int(les.get("length") or 1)
        rows.append([
            WEEKDAYS[int(les.get("dayOfWeek") or 1) - 1],
            f"第{begin}-{begin + length - 1}节",
            clock,
            les.get("name") or les.get("displayCourseName") or "?",
            les.get("location") or les.get("onlineLocation") or "-",
            les.get("teacherName") or "-",
        ])
    return rows


def _print_lessons(curriculum: dict, lessons: list[dict], week: int) -> None:
    if not lessons:
        print(f"第 {week} 周没有排课（课表接口返回 0 节课）")
        return
    print(table(["星期", "节次", "时间", "课程", "地点", "教师"],
                _lesson_rows(curriculum, lessons, week)))


def cmd_today(args) -> int:
    sess = session_for(args)
    data = sess.client.fetch_schedule()
    curriculum, lessons = data["curriculum"], data["lessons"]
    week = int(curriculum.get("currentWeek") or 0)
    today = datetime.now().isoweekday()
    todays = [x for x in lessons if int(x.get("dayOfWeek") or 0) == today]
    if args.json:
        emit_json({"week": week, "weekday": today,
                   "lessons": _lesson_rows(curriculum, todays, week)})
        return 0
    print(f"第 {week} 周 {WEEKDAYS[today - 1]}（{datetime.now():%Y-%m-%d}）")
    _print_lessons(curriculum, todays, week)
    return 0


def cmd_next(args) -> int:
    sess = session_for(args)
    full = sess.client.fetch_schedule_full()
    curriculum, lessons = full["curriculum"], full["lessons"]
    now = datetime.now()
    upcoming = []
    for les in lessons:
        for w in expand_weeks(les.get("weeks")):
            span = _lesson_time(curriculum, les, w)
            if span and span[0] >= now:
                upcoming.append((span[0], span[1], w, les))
    upcoming.sort(key=lambda x: x[0])
    if args.json:
        emit_json([{"start": s.isoformat(), "end": e.isoformat(), "week": w,
                    "name": les.get("name"), "location": les.get("location")}
                   for s, e, w, les in upcoming[:args.limit]])
        return 0
    if not upcoming:
        print("全学期课表里没有还没上的课")
        return 0
    for start, end, w, les in upcoming[:args.limit]:
        delta = start - now
        hours = int(delta.total_seconds() // 3600)
        when = f"{hours // 24} 天后" if hours >= 24 else (
            f"{hours} 小时后" if hours else f"{int(delta.total_seconds() // 60)} 分钟后")
        print(f"{start:%m-%d %H:%M}-{end:%H:%M}  第{w}周  "
              f"{les.get('name')}  {les.get('location') or '-'}  （{when}）")
    return 0


def cmd_week(args) -> int:
    sess = session_for(args)
    curriculum = _schedule_curriculum(sess)
    week = args.week or int(curriculum.get("currentWeek") or 1)
    data = sess.client.fetch_schedule(week)
    if args.json:
        emit_json({"week": week, "lessons": _lesson_rows(curriculum, data["lessons"], week)})
        return 0
    print(f"第 {week} 周（共 {curriculum.get('maxWeek') or '?'} 周）")
    _print_lessons(curriculum, data["lessons"], week)
    return 0


def cmd_ics(args) -> int:
    sess = session_for(args)
    full = sess.client.fetch_schedule_full()
    text = build_ics(full["lessons"], full["curriculum"],
                     cal_name=args.name or "课表")
    path = Path(args.out or "课表.ics").expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="")
    events = text.count("BEGIN:VEVENT")
    print(f"✓ {events} 个事件 → {path}")
    return 0


# ---------------------------------------------------------------- 考试 / 通知

def _notice_exam_entries(items: list[dict]) -> list[dict]:
    """通知附件里的考试条目：解析 attachment JSON 的 intoexamorwork URL。"""
    from urllib.parse import urlparse, parse_qs
    seen = set()
    out = []
    for it in items:
        att = it.get("attachment") or ""
        if "exam" not in att:
            continue
        try:
            for a in json.loads(att):
                w = a.get("att_web") or {}
                if w.get("examOrWork") != "exam":
                    continue
                eid = w.get("examOrWorkId")
                if not eid or eid in seen:
                    continue
                seen.add(eid)
                url = w.get("url") or ""
                qs = parse_qs(urlparse(url).query)
                out.append({
                    "examId": eid,
                    "title": w.get("title") or "",
                    "courseId": w.get("courseId") or "",
                    "classId": w.get("clazzId") or "",
                    "url": url,
                    "courseName": "",
                    "noticeTime": it.get("insertTime") or it.get("sendTime") or "",
                    "content": (it.get("content") or "").replace("\r", " ").strip(),
                    "tId": (qs.get("taskrefId") or [""])[0],
                })
        except (json.JSONDecodeError, TypeError):
            continue
    return out


def cmd_exam(args) -> int:
    sess = session_for(args)
    if args.course_exam:
        items = sess.client.fetch_notices(limit=50)
        entries = _notice_exam_entries(items)
        if args.json:
            emit_json(entries)
            return 0
        if not entries:
            print("通知里没有课程内考试")
            return 0
        rows = []
        for e in entries:
            # 从 content 里提取考试时间
            ct = e["content"]
            dates = re.findall(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", ct)
            start = dates[0] if dates else ""
            end = dates[1] if len(dates) >= 2 else ""
            rows.append([e["title"], e["courseId"], e["classId"], e["examId"], start, end])
        print(table(["考试", "courseId", "classId", "examId", "开始", "结束"], rows))
        print(f"\n共 {len(entries)} 场课程内考试")
        return 0
    raw = sess.client.fetch_exams()
    parsed = parse_exam_rows(raw)
    if args.json:
        emit_json(parsed or raw)
        return 0
    if not raw:
        print("考试列表为空")
        return 0
    rows = []
    for r in parsed:
        rows.append([f"{r['start']:%m-%d %H:%M}", r["name"], r["status"],
                     r["answer"], r["score"], r["mode"]])
    if rows:
        print(table(["开始时间", "考试", "状态", "作答", "分数", "方式"], rows))
    else:  # 行格式漂移时退回原始单元格
        print(table([f"列{i + 1}" for i in range(len(raw[0]))], raw))
    print(f"\n共 {len(raw)} 场考试")
    return 0


def cmd_notice(args) -> int:
    sess = session_for(args)
    items = sess.client.fetch_notices(limit=args.limit,
                                      unread_only=args.unread,
                                      keyword=args.keyword or "")
    if args.json:
        emit_json(items)
        return 0
    if not items:
        print("没有通知" + ("（未读）" if args.unread else ""))
        return 0
    rows = []
    for it in items:
        ts = it.get("insertTime") or it.get("sendTime") or 0
        when = datetime.fromtimestamp(int(ts) / 1000).strftime("%m-%d %H:%M") if ts else "-"
        rows.append(["未读" if str(it.get("isread", "1")) == "0" else "已读",
                     when, it.get("createrName") or "-",
                     (it.get("title") or "?").replace("\r", " ")])
    print(table(["状态", "时间", "来源", "标题"], rows))
    if args.content:
        print()
        for it in items:
            print(f"── {it.get('title') or '?'}")
            print((it.get("content") or "").replace("\r\n", "\n").replace("\r", "\n"))
            print()
    return 0


# ---------------------------------------------------------------- 进度 / 章节

def cmd_progress(args) -> int:
    sess = session_for(args)
    rows = sess.client.fetch_progress_overview()
    if args.json:
        emit_json(rows)
        return 0
    out = []
    for r in rows:
        if r["error"]:
            out.append([r["course"], "-", "-", r["error"]])
        elif not r["total"]:
            out.append([r["course"], r["done"] or 0, 0, "无任务点"])
        else:
            out.append([r["course"], r["done"], r["total"],
                        bar(r["done"], r["total"])])
    print(table(["课程", "已完成", "任务点", "进度"], out))
    done = sum(r["done"] or 0 for r in rows)
    total = sum(r["total"] or 0 for r in rows)
    print(f"\n{len(rows)} 门课，任务点 {done}/{total}"
          + (f"（{done / total * 100:.1f}%）" if total else ""))
    return 0


def cmd_chapters(args) -> int:
    sess = session_for(args)
    course = resolve_course(sess, args.course)
    data = sess.client.fetch_chapters(course)
    progress = data.get("progress")
    if args.json:
        emit_json({"course": course["name"],
                   "progress": list(progress) if progress else None,
                   "nodes": data.get("nodes") or []})
        return 0
    if progress and progress[1]:
        print(f"{course['name']}  任务点 {progress[0]}/{progress[1]}  {bar(*progress)}")
    elif progress:
        print(f"{course['name']}  任务点 {progress[0]}/{progress[1]}（这门课没有任务点）")
    else:
        print(f"{course['name']}  （没有任务点进度）")
    for level, text in data.get("nodes") or []:
        print(("" if level == 0 else "  ") + text)
    return 0


# ---------------------------------------------------------------- 资料 / 云盘

def cmd_materials(args) -> int:
    sess = session_for(args)
    course = resolve_course(sess, args.course)
    if args.search:
        items = sess.client.fetch_materials_recursive(course, args.search)
        if args.json:
            emit_json(items)
            return 0
        if not items:
            print(f"资料区里没有名字含「{args.search}」的文件")
            return 0
        print(table(["类型", "路径", "data_id"],
                    [[i["type"], i["path"], i["data_id"]] for i in items]))
        return 0
    items = sess.client.fetch_materials(course, folder_data_id=args.folder or 0,
                                        folder_enc=args.folder_enc or "")
    if args.json:
        emit_json(items)
        return 0
    if not items:
        print(f"「{course['name']}」资料区是空的（或未开放）")
        return 0
    rows = [["目录" if i["type"] == "afolder" else i["type"], i["name"], i["data_id"]]
            for i in items]
    print(table(["类型", "名称", "data_id"], rows))
    print(f"\n共 {len(items)} 项；下钻子目录用 --folder <data_id> --folder-enc <enc>，"
          f"下载用 download")
    return 0


def _material_targets(sess, course: dict, args) -> list[dict]:
    if args.search:
        hits = sess.client.fetch_materials_recursive(course, args.search)
        return [h for h in hits if h["type"] != "afolder"]
    items = sess.client.fetch_materials(course)
    files = [i for i in items if i["type"] != "afolder"]
    if not files:
        raise ValueError(f"「{course['name']}」资料区第一层没有文件"
                         f"（只有文件夹时用 --search 关键词递归找）")
    return files


def cmd_download(args) -> int:
    sess = session_for(args)
    course = resolve_course(sess, args.course)
    targets = _material_targets(sess, course, args)
    if not args.all:
        targets = targets[:1]
    if not targets:
        raise ValueError("没有匹配的文件")
    out_dir = Path(args.out or os.path.join(
        DEFAULT_DOWNLOAD_DIR, sanitize_filename(course["name"], "course")))
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for i, item in enumerate(targets):
        if i:
            pause()
        LOG.step(f"下载 {item['name']} …")
        got = sess.client.download_material(course, item["data_id"], str(out_dir),
                                            filename=item["name"])
        results.append({"name": item["name"], **got})
    if args.json:
        emit_json(results)
        return 0
    for r in results:
        size = r.get("size") or 0
        print(f"✓ {r['path']}  ({size / 1024:.0f}KB)")
    return 0


def cmd_pan(args) -> int:
    sess = session_for(args)
    data = sess.client.fetch_pan_files(folder_id=args.folder or "")
    if args.json:
        emit_json(data)
        return 0
    print(f"{data['where']}（共 {data['total']} 项）")
    if not data["items"]:
        print("（空）")
        return 0
    print(table(["类型", "名称", "大小", "id"],
                [["目录" if i["kind"] == "folder" else "文件", i["name"],
                  i["size"] or "-", i["id"]] for i in data["items"]]))
    return 0


# ---------------------------------------------------------------- 作业全量

def cmd_hw_ls(args) -> int:
    sess = session_for(args)
    course = resolve_course(
        sess,
        args.course or "",
        getattr(args, "course_id", "") or "",
        getattr(args, "class_id", "") or "")
    items = work_items(sess, course)
    if args.json:
        emit_json([{"course": course["name"], **it} for it in items])
        return 0
    if not items:
        print(f"「{course['name']}」没有作业（或作业功能未开放）")
        return 0
    print(table(["序号", "状态", "作业"],
                [[it["index"], it["status"], it["title"]] for it in items]))
    print(f"\n共 {len(items)} 份（含已交；序号供 hw-info/probe/submit 使用）")
    return 0

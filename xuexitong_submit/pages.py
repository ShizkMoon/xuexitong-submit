# -*- coding: utf-8 -*-
"""作答页（mooc-ans/mooc2/work/dowork）解析。

页面是服务端渲染 + 前端填充的混合体，真正提交时浏览器执行的是
`$("#submitForm").serialize()`，所以这里也只认 submitForm 表单内的
name= 控件——页面里表单外的 hidden（如 addTimes/limitWorkSubmitTimes）
不属于 payload，不能混进来。
"""

from __future__ import annotations

import html as html_mod
import re
from urllib.parse import urlparse

from .models import DoworkPage, Question, UploadContext
from .session import WorkNotEditable, strip_tags

FORM_ID = "submitForm"
UPLOAD_BASE_PATH = "/upload-ans"
DEFAULT_UPLOAD_PATH = "/ueditorupload/attachment"

# 题型名 → answertype 代码（页面没给 answertype 隐藏域时的兜底映射）
ANSWER_TYPE_BY_NAME = {
    "单选题": "0", "多选题": "1", "填空题": "2", "判断题": "3",
    "简答题": "4", "论述题": "6", "编程题": "9", "其他题": "8", "其他": "8",
}


def _attr(tag: str, name: str) -> str:
    """取标签属性值（双引号/单引号/裸值三种写法）。"""
    pat = r'\b%s\s*=\s*' % re.escape(name)
    m = (re.search(pat + r'"([^"]*)"', tag)
         or re.search(pat + r"'([^']*)'", tag)
         or re.search(pat + r"([^\s>]+)", tag))
    return html_mod.unescape(m.group(1)) if m else ""


def _form_block(page_html: str) -> str:
    """截取 submitForm 表单块（页面只有这一个 form）。"""
    m = re.search(r'<form\b[^>]*id="%s"[^>]*>' % FORM_ID, page_html)
    if not m:
        # 有的页面把 id 写在 name 前面/用单引号，退一步只认 name
        m = re.search(r"<form\b[^>]*name=['\"]%s['\"][^>]*>" % FORM_ID, page_html)
    if not m:
        raise WorkNotEditable(
            "页面里没有提交表单（submitForm）：多半是只读预览页或已截止，无法作答")
    end = page_html.find("</form>", m.end())
    return page_html[m.start():end if end > 0 else len(page_html)]


def _absolute(url: str, base: str) -> str:
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http"):
        return url
    origin = "{0.scheme}://{0.netloc}".format(urlparse(base))
    return origin + (url if url.startswith("/") else "/" + url)


def _named_inputs(block: str) -> list[tuple[str, str]]:
    """表单内所有带 name 的 input，保持页面顺序（= serialize() 的顺序）。"""
    out: list[tuple[str, str]] = []
    for m in re.finditer(r"<input\b[^>]*>", block):
        tag = m.group(0)
        name = _attr(tag, "name")
        if name:
            out.append((name, _attr(tag, "value")))
    return out


def _hidden_inputs(page_html: str) -> dict[str, str]:
    """全页 hidden input 的 id→value（uploadEnc/userId/uploadTimeStamp 都在这里）。"""
    out: dict[str, str] = {}
    for m in re.finditer(r"<input\b[^>]*type=\"hidden\"[^>]*>", page_html):
        tag = m.group(0)
        key = _attr(tag, "id")
        if key:
            out[key] = _attr(tag, "value")
    return out


def _js_var(page_html: str, name: str) -> str:
    """取 window["X"] = '...' 或 window["X"]='...' 的字符串值。"""
    m = (re.search(r'window\["%s"\]\s*=\s*[\'"]([^\'"]*)[\'"]' % re.escape(name), page_html)
         or re.search(r"window\.%s\s*=\s*['\"]([^'\"]*)['\"]" % re.escape(name), page_html))
    return m.group(1) if m else ""


def _options(seg: str) -> list[tuple[str, str]]:
    """题目段里的选项列表：`<ul class="mark_letter"><li>A. <p>文本</p></li>`。

    字母从条目文本开头的单个大写字母取（判断题的「对/错」没有字母，返回空字母）；
    取不到字母的选项保留整段文本，保证 ${options} 与 --choice 选文本都能用。
    """
    m = re.search(r'<ul\b[^>]*class="[^"]*mark_letter[^"]*"[^>]*>([\s\S]*?)</ul>', seg)
    if not m:
        return []
    out: list[tuple[str, str]] = []
    for li in re.findall(r"<li\b[^>]*>([\s\S]*?)(?=<li\b|\Z)", m.group(1)):
        text = strip_tags(li).strip()
        if not text:
            continue
        mm = re.match(r"^([A-Z])[.、．]\s*(.*)$", text)
        out.append((mm.group(1), mm.group(2).strip()) if mm else ("", text))
    return out


def _questions(block: str, hidden: dict[str, str]) -> list[Question]:
    marks = list(re.finditer(r'<div\b[^>]*id="question(\d+)"[^>]*>', block))
    questions: list[Question] = []
    for i, m in enumerate(marks):
        qid = m.group(1)
        tag = m.group(0)
        seg_end = marks[i + 1].start() if i + 1 < len(marks) else len(block)
        seg = block[m.end():seg_end]
        stem = ""
        sm = re.search(r'<h3\b[^>]*class="[^"]*mark_name[^"]*"[^>]*>([\s\S]*?)</h3>', seg)
        if sm:
            stem = sm.group(1).strip()
        type_name = _attr(tag, "typeName")
        answer_type = (hidden.get(f"answertype{qid}")
                       or ANSWER_TYPE_BY_NAME.get(type_name, ""))
        questions.append(Question(qid=qid, number=i + 1, type_name=type_name,
                                  answer_type=answer_type, stem_html=stem,
                                  options=_options(seg)))
    return questions


def _upload_context(page_html: str, page_url: str, hidden: dict[str, str]) -> UploadContext:
    """上传凭据：enc/时间戳/uid 来自 hidden input，路径来自页面的 UEDITOR 配置。"""
    enc = hidden.get("uploadEnc") or _js_var(page_html, "uploadEnc")
    stamp = hidden.get("uploadTimeStamp") or _js_var(page_html, "currentTime")
    user_id = hidden.get("userId")
    if not user_id:
        m = re.search(r"[?&]uid=(\d+)", page_html)
        user_id = m.group(1) if m else ""
    upload_type = hidden.get("uploadtype") or _js_var(page_html, "uploadType") or "work"
    # fileUrl = ServerHost.uploadDomain + "/ueditorupload/attachment?uploadtype=work"
    m = re.search(r'fileUrl\s*=\s*ServerHost\.uploadDomain\s*\+\s*"([^"]+)"', page_html)
    path = (m.group(1) if m else DEFAULT_UPLOAD_PATH).split("?")[0]
    origin = "{0.scheme}://{0.netloc}".format(urlparse(page_url))
    return UploadContext(endpoint=origin + UPLOAD_BASE_PATH + path,
                         enc=enc, timestamp=stamp, user_id=user_id,
                         upload_type=upload_type, referer=page_url)


def _title(page_html: str) -> str:
    m = (re.search(r'<h2\b[^>]*role="option"[^>]*>([^<]+)</h2>', page_html)
         or re.search(r"<h2\b[^>]*>([^<]+)</h2>", page_html)
         or re.search(r"<title>([^<]+)</title>", page_html))
    return html_mod.unescape(m.group(1)).strip() if m else ""


def parse_dowork(page_html: str, page_url: str) -> DoworkPage:
    """作答页 HTML → DoworkPage。表单缺 action 视为不可提交。"""
    block = _form_block(page_html)
    form_tag = re.search(r"<form\b[^>]*>", block).group(0)
    action = _attr(form_tag, "action")
    if not action:
        raise WorkNotEditable("提交表单没有 action（只读页），无法提交")
    hidden = _hidden_inputs(page_html)
    questions = _questions(block, hidden)
    if not questions:
        raise WorkNotEditable("作答页里没解析到题目（页面结构可能变了）")
    return DoworkPage(
        url=page_url,
        title=_title(page_html),
        action_url=_absolute(action, page_url),
        form_fields=_named_inputs(block),
        questions=questions,
        upload=_upload_context(page_html, page_url, hidden),
        hidden=hidden,
        raw_html=page_html,
    )


def describe(page: DoworkPage) -> dict:
    """probe 子命令的结构化输出。"""
    return {
        "url": page.url,
        "title": page.title,
        "action": page.action_url,
        "courseId": page.course_id,
        "classId": page.class_id,
        "cpi": page.cpi,
        "workId": page.work_id,
        "answerId": page.answer_id,
        "standardEnc": page.standard_enc,
        "enc_work": page.enc_work,
        "totalQuestionNum": page.total_question_num,
        "formFields": dict(page.form_fields),
        "hidden": page.hidden,
        "upload": {
            "endpoint": page.upload.endpoint,
            "enc": page.upload.enc,
            "timestamp": page.upload.timestamp,
            "userId": page.upload.user_id,
            "uploadtype": page.upload.upload_type,
        },
        "questions": [
            {"qid": q.qid, "number": q.number, "type": q.answer_type,
             "typeName": q.type_name, "stem": q.stem_text[:200],
             "options": [{"letter": letter, "text": text}
                         for letter, text in q.options]}
            for q in page.questions
        ],
    }


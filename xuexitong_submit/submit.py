# -*- coding: utf-8 -*-
"""作业提交：按页面自己的提交逻辑构造 payload，POST addStudentWorkNewWeb。

对齐的是作答页里的两段前端代码：
  - 提交：submitValidate → ready2Submit → confirmSubmitWork
      confirmSubmitWork() 取 $("#submitForm").attr("action") 拼
      &ua=pc&formType=post&saveStatus=1&version=1，body 是 form.serialize()
  - 暂存：saveWork() 先把 answerwqbid 填成 "qid1,qid2,"、pyFlag 置 1，
      再拼 &pyFlag=1&ua=..&formType=post&saveStatus=1&version=1
所以 payload 字段集合不靠手抄，直接来自表单里的 name= 控件；本模块只负责
往 answer{qid} / answerEditor{qid}{n} 这两个页面自己的字段里填值。
"""

from __future__ import annotations

import html as html_mod
import json
import re
from pathlib import Path

from .models import Answer, DoworkPage, LOG, Question
from .session import (AntiSpiderRequired, LoginRequired, pause,
                      request_with_retry)

MODE_SUBMIT = "submit"
MODE_TEMP_SAVE = "temp-save"

# 前端 version() 里固定追加的查询参数（saveStatus 与 version 是硬编码的 1）
URL_SUFFIX = {
    MODE_SUBMIT: "&ua=pc&formType=post&saveStatus=1&version=1",
    MODE_TEMP_SAVE: "&pyFlag=1&ua=pc&formType=post&saveStatus=1&version=1",
}

URL_WORK_VALIDATE = "https://mooc1.chaoxing.com/mooc-ans/work/validate"

CHOICE_TYPES = ("0", "1", "3")
TRUE_WORDS = {"对", "正确", "是", "true", "t", "√", "yes"}
FALSE_WORDS = {"错", "错误", "否", "false", "f", "×", "no"}
LETTERS_ONLY = re.compile(r"[A-Za-z](?:[\s,，、;；]*[A-Za-z])*")


def _is_letters(text: str) -> bool:
    """输入是选项字母（"A" / "A,D" / "AD"），而不是一个单词（"beta"）。

    单选/多选的字母都是大写；小写只在单字母时当字母看（方便手输 "a"）。
    这样 "beta" 会走选项文本匹配而不是被拆成 B、E、T、A。
    """
    if not LETTERS_ONLY.fullmatch(text):
        return False
    alpha = [ch for ch in text if ch.isalpha()]
    return len(alpha) == 1 or all(ch.isupper() for ch in alpha)


class SubmitRejected(RuntimeError):
    """服务端接受了请求但拒绝这次提交（status=false）。"""


def wrap_text_answer(text: str) -> str:
    """纯文本转编辑器认识的 HTML；已经是 HTML 的原样保留。"""
    t = (text or "").strip()
    if not t:
        return ""
    if re.search(r"</?[a-zA-Z][^>]*>", t):
        return t
    return "".join(f"<p>{html_mod.escape(line.strip())}</p>"
                   for line in t.splitlines() if line.strip())


def encode_choice(question: Question, raw: str, kind: str = "") -> str:
    """--choice 的输入 → 页面 answer{qid} 的值。

    单选：单个字母；多选：字母连写（已交作业的「我的答案」就是 "AD"，没有逗号）；
    判断题：对/错 → true/false。判断这一条本账号没有判断题作业可验，见 README。
    也接受选项文本（"distract"）或带分隔的字母（"A,D"）。
    """
    text = (raw or "").strip()
    if not text:
        return ""
    answer_type = kind or question.answer_type
    if answer_type == "3":
        low = text.lower()
        if low in TRUE_WORDS:
            return "true"
        if low in FALSE_WORDS:
            return "false"
    if _is_letters(text):
        letters = sorted({ch.upper() for ch in text if ch.isalpha()})
        if answer_type == "1":
            return "".join(letters)
        if len(letters) > 1:
            LOG.warn(f"qid {question.qid} 是单选题，只取第一个字母 {letters[0]}"
                     f"（收到 {''.join(letters)}）")
        return letters[0]
    for letter, opt_text in question.options:
        if letter and (text == opt_text or (len(text) > 1 and text in opt_text)):
            LOG.debug(f"qid {question.qid}：选项文本「{text}」→ {letter}")
            return letter
    return text


def encode_auto_answer(question: Question, raw: str, kind: str = "") -> str:
    """题库/JSON 里的答案 → 该题型的 payload 值。客观题走选项编码，其余按正文。"""
    if (kind or question.answer_type) in CHOICE_TYPES:
        return encode_choice(question, raw, kind)
    return wrap_text_answer(raw)


def _qid_list(page: DoworkPage) -> str:
    """ready2Submit 里的 qids 串：每题 qid 加尾随逗号。"""
    return "".join(f"{q.qid}," for q in page.questions)


def editor_field(page: DoworkPage, name: str) -> tuple[str, int] | None:
    """answerEditor{qid}{n} → (qid, n)。qid 与 n 都是数字，按页面已知 qid 切。"""
    if not name.startswith("answerEditor"):
        return None
    rest = name[len("answerEditor"):]
    for q in page.questions:
        if rest.startswith(q.qid) and rest[len(q.qid):].isdigit():
            return q.qid, int(rest[len(q.qid):])
    return None


def build_request(page: DoworkPage, answers: dict[str, Answer],
                  mode: str = MODE_SUBMIT) -> tuple[str, list[tuple[str, str]]]:
    """构造 (提交 URL, form 字段)。字段顺序沿用页面表单顺序。"""
    if mode not in URL_SUFFIX:
        raise ValueError(f"未知提交模式：{mode}")
    url = page.action_url + URL_SUFFIX[mode]
    qids = _qid_list(page)
    fields: list[tuple[str, str]] = []
    placed: set[str] = set()
    for name, value in page.form_fields:
        if name.startswith("answertype"):
            qid = name[len("answertype"):]
            answer = answers.get(qid)
            if answer is not None:
                question = page.question(qid)
                fields.append((name, answer.type_override
                               or (question.answer_type if question else value)))
                fields.append((f"answer{qid}", answer.value))
                placed.add(qid)
                continue
        elif name.startswith("answerEditor"):
            target = editor_field(page, name)
            if target and target[0] in answers:
                qid, index = target
                blanks = answers[qid].blanks
                if index in blanks:
                    fields.append((name, blanks[index]))
                    placed.add(qid)
                    continue
        elif name == "pyFlag":
            # 暂存必须 pyFlag=1；提交时前端 val(undefined) 等于不改，保持空
            fields.append((name, "1" if mode == MODE_TEMP_SAVE else ""))
            continue
        elif name == "answerwqbid":
            fields.append((name, qids))
            continue
        elif name.startswith("answer"):
            qid = name[len("answer"):]
            if qid in answers and qid not in placed:
                fields.append((name, answers[qid].value))
                placed.add(qid)
                continue
        fields.append((name, value))
    for qid, answer in answers.items():
        if qid not in placed:
            fields.append((f"answer{qid}", answer.value))
    return url, fields


def _pick_target(page: DoworkPage):
    """--text/--attach 只有一个落点时用它；多题必须走 --answer-json。"""
    if len(page.questions) == 1:
        return page.questions[0]
    textable = [q for q in page.questions if q.is_text_answer]
    if len(textable) == 1:
        return textable[0]
    listing = "、".join(f"{q.qid}({q.type_name or q.answer_type})" for q in page.questions)
    raise ValueError(
        f"这份作业有 {len(page.questions)} 道题，--text/--attach 无法确定填哪道：{listing}。"
        f"请用 --answer-json / --choice / --blank 按 qid 指定答案")


def _slot(answers: dict[str, Answer], qid: str) -> Answer:
    if qid not in answers:
        answers[qid] = Answer(qid=qid)
    return answers[qid]


def _parse_pairs(items, what: str) -> list[tuple[str, str]]:
    """`qid=值` 形式重复参数 → [(qid, 值)]；`qid.1=值` 的序号部分一并返回。"""
    out = []
    for item in items:
        if "=" not in item:
            raise ValueError(f"{what} 要写成 qid=值，收到：{item}")
        qid, value = item.split("=", 1)
        qid = qid.strip()
        if not qid:
            raise ValueError(f"{what} 缺少 qid：{item}")
        out.append((qid, value))
    return out


def _load_answer_json(page: DoworkPage, spec: str) -> dict:
    """--answer-json 既接受内联 JSON，也接受文件路径（老用法）。"""
    text = spec.strip()
    if not text.startswith("{"):
        path = Path(spec).expanduser()
        if not path.exists():
            raise FileNotFoundError(f"--answer-json 既不是内联 JSON 也不是文件：{spec}")
        text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("--answer-json 顶层必须是 {qid: 答案} 对象")
    return data


def _fill_blanks(answer: Answer, question: Question, values: dict[int, str],
                 editor_indexes: list[int]) -> None:
    """把 --blank 的值落到 Answer：有 answerEditor 字段就按空位填，否则拼进正文。"""
    whole = values.pop(0, "")
    if editor_indexes:
        if whole:
            lines = [x.strip() for x in whole.splitlines() if x.strip()]
            targets = sorted(editor_indexes)
            if len(targets) == 1:
                answer.blanks[targets[0]] = lines[0] if lines else whole.strip()
            elif len(lines) == len(targets):
                for idx, line in zip(targets, lines):
                    answer.blanks[idx] = line
            else:
                LOG.warn(f"qid {question.qid} 有 {len(targets)} 个空，给了 {len(lines)} 行答案，"
                         f"按顺序填前 {len(lines)} 个")
                for idx, line in zip(targets, lines):
                    answer.blanks[idx] = line
    answer.blanks.update({k: v for k, v in values.items() if v})
    if not editor_indexes and (answer.blanks or whole):
        seq = [answer.blanks[k] for k in sorted(answer.blanks)] or [whole]
        answer.value = answer.value or wrap_text_answer("\n".join(seq))


def assemble_answers(sess, page: DoworkPage, *, text: str | None = None,
                     text_file: str | None = None, attachments=(),
                     answer_json: str | None = None, choices=(),
                     blanks=(), answerer=None) -> dict[str, Answer]:
    """把 --text/--attach/--answer-json/--choice/--blank/--auto 归一成
    {qid: Answer}。answerer 非空时对没给答案的题查题库。"""
    if text and text_file:
        raise ValueError("--text 与 --text-file 只能给一个")
    if text_file:
        text = Path(text_file).expanduser().read_text(encoding="utf-8")
    answers: dict[str, Answer] = {}

    if answer_json:
        for qid, value in _load_answer_json(page, answer_json).items():
            qid = str(qid)
            question = page.question(qid)
            if question is None:
                raise ValueError(f"--answer-json 里的 qid {qid} 不在作答页上")
            slot = _slot(answers, qid)
            if isinstance(value, dict):
                body = value.get("answer", value.get("text", ""))
                if value.get("type") not in (None, ""):
                    slot.type_override = str(value["type"])
                slot.value = encode_auto_answer(question, str(body), slot.type_override)
                for path in value.get("attach") or []:
                    slot.value += _upload_one(sess, page, path).embed_html
            else:
                slot.value = encode_auto_answer(question, str(value))

    for qid, raw in _parse_pairs(choices, "--choice"):
        question = page.question(qid)
        if question is None:
            raise ValueError(f"--choice 里的 qid {qid} 不在作答页上")
        _slot(answers, qid).value = encode_choice(question, raw)

    blank_values: dict[str, dict[int, str]] = {}
    for qid, raw in _parse_pairs(blanks, "--blank"):
        index = 0
        if "." in qid:
            qid, _, num = qid.partition(".")
            index = int(num) if num.isdigit() else 0
        question = page.question(qid)
        if question is None:
            raise ValueError(f"--blank 里的 qid {qid} 不在作答页上")
        blank_values.setdefault(qid, {})[index] = raw
    for qid, values in blank_values.items():
        question = page.question(qid)
        indexes = [editor_field(page, name)[1] for name, _ in page.form_fields
                   if editor_field(page, name) and editor_field(page, name)[0] == qid]
        _fill_blanks(_slot(answers, qid), question, values, indexes)

    if text or attachments:
        target = _pick_target(page)
        body = wrap_text_answer(text or "")
        for path in attachments:
            body += _upload_one(sess, page, path).embed_html
        _slot(answers, target.qid).value += body

    if answerer is not None:
        _fill_from_answerer(answers, page, answerer)

    if not answers:
        raise ValueError("没有答案内容：用 --text / --text-file / --attach / "
                         "--answer-json / --choice / --blank / --auto 提供")
    for qid, answer in answers.items():
        if answer.is_empty():
            LOG.warn(f"qid {qid} 的答案是空的，照原样提交")
    return answers


def _fill_from_answerer(answers: dict[str, Answer], page: DoworkPage, answerer) -> None:
    """--auto：逐题查题库，查到的按题型编码，查不到的留空并警告。"""
    missing = []
    for question in page.questions:
        slot = answers.get(question.qid)
        if slot is not None and not slot.is_empty():
            continue
        hit = answerer.query(question)
        if hit is None:
            missing.append(question)
            continue
        raw, source = hit
        _slot(answers, question.qid).value = encode_auto_answer(question, raw)
        LOG.step(f"题库命中 [{question.number}] {question.qid} ← {source}：{raw[:40]}")
    if missing:
        LOG.warn("题库没查到的题：" + "、".join(f"{q.number}({q.qid})" for q in missing))


def _upload_one(sess, page: DoworkPage, path):
    from .upload import upload_file

    pause()
    result = upload_file(sess, page.upload, path)
    LOG.step(f"已上传 {result.original} → {result.objectid}")
    return result


def check_submit_allowed(sess, page: DoworkPage) -> int:
    """提交前的 /work/validate 探测。

    实测正常会话返回 status=3（前端据此走 ready2Submit 正常提交）；
    status=1 是账号异常，status=2 才是要图片验证码。不能把 3 当拦截。
    """
    resp = request_with_retry(
        sess.client, "GET", URL_WORK_VALIDATE,
        params={"courseId": page.course_id, "classId": page.class_id, "cpi": page.cpi},
        headers={"Referer": page.url, "X-Requested-With": "XMLHttpRequest"})
    try:
        data = resp.json()
    except ValueError:
        LOG.debug(f"/work/validate 返回非 JSON：{resp.text[:120]}")
        return 0
    status = data.get("status")
    if status == 1:
        raise LoginRequired("提交前校验失败：账号异常，请重新登录后再试")
    if status == 2:
        raise AntiSpiderRequired("提交前校验要求输入图片验证码（/work/validate status=2）")
    return int(status or 0)


def submit_work(sess, page: DoworkPage, answers: dict[str, Answer],
                mode: str = MODE_SUBMIT, dry_run: bool = False) -> dict:
    """执行提交/暂存；dry_run 只返回构造好的 URL 与字段，不发请求。"""
    url, fields = build_request(page, answers, mode)
    plan = {"mode": mode, "dryRun": dry_run, "url": url,
            "fields": fields, "questions": [q.qid for q in page.questions]}
    if dry_run:
        return plan
    if mode == MODE_SUBMIT:
        check_submit_allowed(sess, page)
        pause()
    resp = sess.post(url, fields, headers={
        "Referer": page.url,
        "Origin": "https://mooc1.chaoxing.com",
        "X-Requested-With": "XMLHttpRequest",
    })
    try:
        payload = resp.json()
    except ValueError:
        raise SubmitRejected(
            f"提交接口返回非 JSON（HTTP {resp.status_code}）：{resp.text[:300]}")
    plan["response"] = payload
    if not payload.get("status"):
        raise SubmitRejected(
            f"提交被拒绝：{payload.get('msg') or payload.get('message') or payload}")
    return plan

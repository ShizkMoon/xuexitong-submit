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
from datetime import datetime
from pathlib import Path

from .models import Answer, DoworkPage, LOG, Question
from .errors import AnswerValidationError, SubmissionUncertain, SubmitRejected
from .session import AntiSpiderRequired, LoginRequired, RequestUncertain, pause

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
        return "".join(letters)
    for letter, opt_text in question.options:
        if letter and (text == opt_text or (len(text) > 1 and text in opt_text)):
            LOG.debug(f"qid {question.qid}：选项文本「{text}」→ {letter}")
            return letter
    return text


def encode_combined_answer(question: Question, raw) -> str:
    """Encode type 19's native child-id JSON, never rich-text wrap it."""
    children = {child.qid: child for child in question.children}
    if not children:
        raise ValueError(f"qid {question.qid} 的组合题没有可识别的小题")
    if isinstance(raw, str):
        if not raw.strip():
            raw = {}
        else:
            try:
                raw = json.loads(raw)
            except ValueError as exc:
                raise ValueError(f"qid {question.qid} 组合题答案必须是小题映射或原生 JSON") from exc
    entries = raw if isinstance(raw, list) else [raw]
    found = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError(f"qid {question.qid} 组合题答案必须是小题对象")
        for child_id, value in entry.items():
            child_id = str(child_id)
            child = children.get(child_id)
            if child is None:
                raise ValueError(f"qid {question.qid} 包含未知小题 {child_id}")
            if child_id in found:
                raise ValueError(f"qid {question.qid} 重复小题 {child_id}")
            if isinstance(value, dict):
                if set(value) - {"type", "answer"} or "answer" not in value:
                    raise ValueError(f"小题 {child_id} 必须使用 type/answer 字段")
                supplied_type = value.get("type", child.answer_type)
                if isinstance(supplied_type, bool) or str(supplied_type) != child.answer_type:
                    raise ValueError(f"小题 {child_id} 不允许覆盖题型")
                value = value["answer"]
            if child.answer_type in CHOICE_TYPES:
                value = encode_choice(child, "" if value is None else str(value))
                if child.answer_type == "3" and value in {"true", "false"}:
                    value = value == "true"
            elif child.answer_type == "19":
                value = json.loads(encode_combined_answer(child, value))
            found[child_id] = {"type": int(child.answer_type), "answer": value}
    # Native setReadComprehensionAnswer creates ONE answerObj, then pushes it
    # once into answer. All sibling UUIDs belong in that same object.
    return json.dumps([{child.qid: found[child.qid] for child in question.children
                        if child.qid in found}], ensure_ascii=False, separators=(",", ":"))


def encode_auto_answer(question: Question, raw, kind: str = "") -> str:
    """题库/JSON 里的答案 → 该题型的 payload 值。客观题走选项编码，其余按正文。"""
    answer_type = kind or question.answer_type
    if answer_type == "19":
        return encode_combined_answer(question, raw)
    if answer_type in CHOICE_TYPES:
        return encode_choice(question, "" if raw is None else str(raw), kind)
    return wrap_text_answer("" if raw is None else str(raw))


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


def extract_saved_answers(page: DoworkPage) -> dict[str, Answer]:
    """从作答页的表单字段里提取已保存的答案（暂存/之前提交的）。

    用于 --resume：把服务器上已保存的答案读回来，作为新提交的基底。
    """
    saved: dict[str, Answer] = {}
    for name, value in page.form_fields:
        if not value.strip():
            continue
        if name.startswith("answertype"):
            continue
        if name.startswith("answerEditor"):
            target = editor_field(page, name)
            if target:
                qid, index = target
                slot = _slot(saved, qid)
                slot.blanks[index] = value
        elif name.startswith("answer") and not name.startswith("answertype"):
            qid = name[len("answer"):]
            if qid and page.question(qid):
                _slot(saved, qid).value = value
    return saved


def build_request(page: DoworkPage, answers: dict[str, Answer],
                  mode: str = MODE_SUBMIT) -> tuple[str, list[tuple[str, str]]]:
    """构造 (提交 URL, form 字段)。字段顺序沿用页面表单顺序。"""
    if mode not in URL_SUFFIX:
        raise ValueError(f"未知提交模式：{mode}")
    url = page.action_url + URL_SUFFIX[mode]
    qids = _qid_list(page)
    fields: list[tuple[str, str]] = []
    placed: set[str] = set()

    def value_of(qid):
        answer = answers[qid]
        question = page.question(qid)
        return (encode_combined_answer(question, answer.value)
                if question and question.answer_type == "19" else answer.value)

    for name, value in page.form_fields:
        if name.startswith("answertype"):
            qid = name[len("answertype"):]
            answer = answers.get(qid)
            if answer is not None:
                question = page.question(qid)
                fields.append((name, answer.type_override
                               or (question.answer_type if question else value)))
                if qid not in placed:
                    fields.append((f"answer{qid}", value_of(qid)))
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
            if qid in answers:
                if qid not in placed:
                    fields.append((name, value_of(qid)))
                    placed.add(qid)
                continue
        fields.append((name, value))
    for qid, answer in answers.items():
        if qid not in placed:
            fields.append((f"answer{qid}", value_of(qid)))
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
                     blanks=(), answerer=None, dry_run: bool = False,
                     base: dict[str, Answer] | None = None) -> dict[str, Answer]:
    """把 --text/--attach/--answer-json/--choice/--blank/--auto 归一成
    {qid: Answer}。answerer 非空时对没给答案的题查题库。
    base 是 --resume 恢复出来的基底答案，被同 qid 的新答案覆盖。"""
    if text and text_file:
        raise ValueError("--text 与 --text-file 只能给一个")
    if text_file:
        text = Path(text_file).expanduser().read_text(encoding="utf-8")
    answers: dict[str, Answer] = dict(base or {})
    uploads: list[tuple[str, str]] = []   # (qid, 本地路径)，最后统一按 qid 排序上传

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
                    if slot.type_override != question.answer_type:
                        raise ValueError(f"qid {qid} 不允许覆盖页面题型")
                slot.value = encode_auto_answer(question, body, slot.type_override)
                for path in value.get("attach") or []:
                    uploads.append((qid, str(path)))
            else:
                slot.value = encode_auto_answer(question, value)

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
        if text:
            # 正文先落位；--text 与 --answer-json 走同一条「文本在前、附件在后」规则
            slot = _slot(answers, target.qid)
            slot.value = wrap_text_answer(text) + slot.value
        for path in attachments:
            uploads.append((target.qid, str(path)))
    for qid, path in sorted(uploads, key=lambda row: row[0]):
        # 附件统一按 qid 排序后上传追加（同 qid 内保持传入顺序）：两条入口
        # （--attach / --answer-json 的 attach）在同一个 qid 上产出同一拼接顺序
        _add_attachment(sess, page, _slot(answers, qid), path, dry_run)

    if answerer is not None:
        _fill_from_answerer(answers, page, answerer)

    if not answers and not dry_run:
        raise ValueError("没有答案内容：用 --text / --text-file / --attach / "
                         "--answer-json / --choice / --blank / --auto 提供")
    for qid, answer in answers.items():
        if answer.is_empty():
            LOG.warn(f"qid {qid} 的答案是空的")
    return answers


def _add_attachment(sess, page, answer, path, dry_run):
    if dry_run:
        answer.planned_attachments.append(str(Path(path).expanduser()))
    else:
        answer.value += _upload_one(sess, page, path).embed_html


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


def check_submit_allowed(sess, page: DoworkPage) -> int | None:
    """提交前的 /work/validate 探测。

    实测正常会话返回 status=3（前端据此走 ready2Submit 正常提交）；
    status=1 是账号异常，status=2 才是要图片验证码。不能把 3 当拦截。
    返回值：3=正常，0=校验未通过，None=探测不到（非 JSON 或没有 status）。
    """
    resp = sess.get(
        URL_WORK_VALIDATE,
        params={"courseId": page.course_id, "classId": page.class_id, "cpi": page.cpi},
        headers={"Referer": page.url, "X-Requested-With": "XMLHttpRequest"})
    try:
        data = resp.json()
    except ValueError:
        LOG.debug(f"/work/validate 返回非 JSON：{resp.text[:120]}")
        return None
    status = data.get("status") if isinstance(data, dict) else None
    if status == 1:
        raise LoginRequired("提交前校验失败：账号异常，请重新登录后再试")
    if status == 2:
        raise AntiSpiderRequired("提交前校验要求输入图片验证码（/work/validate status=2）")
    if status in (None, ""):
        return None
    try:
        return int(status)
    except (TypeError, ValueError):
        return None


def _has_content(value) -> bool:
    if value is None:
        return False
    if isinstance(value, (list, tuple)):
        return bool(value) and all(_has_content(item) for item in value)
    if isinstance(value, dict):
        return bool(value) and all(_has_content(item) for item in value.values())
    text = str(value).strip()
    # Uploaded images/attachments may have no visible text.
    if re.search(r"<(?:img|audio|video|object|iframe)\b|<a\b[^>]*href=", text, re.I):
        return True
    return bool(html_mod.unescape(re.sub(r"<[^>]*>", "", text)).replace("\xa0", " ").strip())


def _value_issues(question: Question, value, *, allow_incomplete: bool) -> list[str]:
    label = f"qid {question.qid}"
    if question.answer_type == "19":
        try:
            native = json.loads(encode_combined_answer(question, value))
        except (ValueError, TypeError) as exc:
            return [str(exc)]
        values = {key: item["answer"] for entry in native for key, item in entry.items()}
        issues = []
        for child in question.children:
            if child.qid not in values:
                if not allow_incomplete:
                    issues.append(f"小题 {child.qid} 缺少答案")
            else:
                issues.extend(_value_issues(child, values[child.qid],
                                            allow_incomplete=allow_incomplete))
        return issues
    if not _has_content(value):
        return [] if allow_incomplete else [f"{label} 答案为空"]
    if question.answer_type == "3":
        if not isinstance(value, bool) and str(value) not in {"true", "false"}:
            return [f"{label} 判断题答案必须是 true/false"]
    elif question.answer_type in {"0", "1"}:
        raw = str(value)
        if not re.fullmatch(r"[A-Z]+", raw):
            return [f"{label} 选择题答案必须是选项字母"]
        if question.answer_type == "0" and len(raw) != 1:
            return [f"{label} 单选题必须且只能选择一个选项"]
        allowed = {letter.upper() for letter, _ in question.options if letter}
        if not allowed:
            return [f"{label} 无法识别有效选项，不能校验答案"]
        invalid = sorted(set(raw) - allowed)
        if invalid:
            return [f"{label} 包含无效选项 {','.join(invalid)}"]
    return []


def validate_answers(page: DoworkPage, answers: dict[str, Answer], *,
                     allow_incomplete: bool = False) -> list[str]:
    """Pure preflight validation; never performs HTTP or uploads."""
    issues = []
    for qid, answer in answers.items():
        if page.question(qid) is None:
            issues.append(f"未知题目 {qid}")
        elif answer.qid != qid:
            issues.append(f"题目 {qid} 的 Answer.qid 不匹配")
    for question in page.questions:
        answer = answers.get(question.qid)
        if answer is None:
            if not allow_incomplete:
                issues.append(f"qid {question.qid} 缺少答案")
            continue
        if answer.type_override and answer.type_override != question.answer_type:
            issues.append(f"qid {question.qid} 不允许覆盖页面题型")
        indexes = [target[1] for name, _ in page.form_fields
                   if (target := editor_field(page, name)) and target[0] == question.qid]
        if indexes:
            for index in indexes:
                if not _has_content(answer.blanks.get(index)) and not allow_incomplete:
                    issues.append(f"qid {question.qid} 第 {index} 空缺少答案")
            if set(answer.blanks) - set(indexes):
                issues.append(f"qid {question.qid} 包含未知填空位置")
        elif question.answer_type in CHOICE_TYPES and answer.planned_attachments:
            issues.append(f"qid {question.qid} 的客观题不支持附件作答")
            issues.extend(_value_issues(question, answer.value,
                                        allow_incomplete=allow_incomplete))
        elif question.answer_type == "19" or not answer.planned_attachments:
            issues.extend(_value_issues(question, answer.value,
                                        allow_incomplete=allow_incomplete))
    return issues


def _pending_file(page: DoworkPage) -> Path:
    """pending 计划文件：按 workId（缺失时用 URL）哈希，一份作业一个文件。"""
    import hashlib
    from .config import CONFIG_DIR
    work_key = hashlib.sha256((page.work_id or page.url).encode()).hexdigest()[:16]
    return CONFIG_DIR / "pending" / f"{work_key}.json"


def _planned_answers(answers: dict[str, Answer]) -> dict:
    """计划里的答案快照：--resume 恢复的唯一来源（不带签名/URL）。"""
    return {qid: {"value": answer.value, "type": answer.type_override,
                  "blanks": {str(index): text
                             for index, text in sorted(answer.blanks.items())}}
            for qid, answer in answers.items()}


def _save_pending(page: DoworkPage, plan: dict) -> str:
    """把未完成的提交计划存到 ~/.xxsubmit/pending/，供 --resume 恢复。

    脱敏：url/fields 含 token 和签名，不落盘；只留答案内容和元数据。"""
    path = _pending_file(page)
    path.parent.mkdir(parents=True, exist_ok=True)
    safe = {k: v for k, v in plan.items() if k not in ("url", "fields", "response")}
    safe["savedAt"] = datetime.now().isoformat()
    safe["workId"] = page.work_id
    safe["workUrl"] = page.url
    path.write_text(json.dumps(safe, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def load_pending(page: DoworkPage) -> dict | None:
    """读回 pending 计划；没有或读坏都当「没有」，不影响正常提交。"""
    try:
        data = json.loads(_pending_file(page).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def pending_answers(page: DoworkPage) -> dict[str, Answer]:
    """--resume 的基底：上次计划里的答案；qid 已不在作答页上的直接丢弃。"""
    planned = (load_pending(page) or {}).get("plannedAnswers")
    if not isinstance(planned, dict):
        return {}
    answers: dict[str, Answer] = {}
    for raw_qid, raw in planned.items():
        question = page.question(str(raw_qid))
        if question is None or not isinstance(raw, dict):
            continue
        answers[question.qid] = Answer(
            qid=question.qid,
            value=str(raw.get("value") or ""),
            type_override=str(raw.get("type") or ""),
            blanks={int(index): str(text)
                    for index, text in (raw.get("blanks") or {}).items()
                    if str(index).isdigit()})
    return answers


def clear_pending(page: DoworkPage) -> None:
    """GC：提交成功后删掉对应 pending 文件，目录不会越积越多。"""
    try:
        _pending_file(page).unlink()
    except OSError:
        pass


def submit_work(sess, page: DoworkPage, answers: dict[str, Answer],
                mode: str = MODE_SUBMIT, dry_run: bool = False) -> dict:
    """执行提交/暂存；dry_run 只返回构造好的 URL 与字段，不发请求。"""
    issues = validate_answers(page, answers)
    blocking = (validate_answers(page, answers, allow_incomplete=True)
                if mode == MODE_TEMP_SAVE else issues)
    if not dry_run and blocking:
        raise AnswerValidationError(blocking)
    if not dry_run and any(answer.planned_attachments for answer in answers.values()):
        raise AnswerValidationError(["存在仅计划上传的附件，请重新组装正式提交答案"])
    url, fields = build_request(page, answers, mode)
    plan = {"mode": mode, "dryRun": dry_run, "url": url,
            "fields": fields, "questions": [q.qid for q in page.questions],
            "validationIssues": issues, "valid": not blocking,
            "plannedAnswers": _planned_answers(answers),
            "plannedAttachments": {qid: answer.planned_attachments
                                   for qid, answer in answers.items()
                                   if answer.planned_attachments}}
    if dry_run:
        return plan
    if mode == MODE_SUBMIT:
        validate_status = check_submit_allowed(sess, page)
        # /work/validate 状态语义：3=正常可提交（记下确证），0=校验未过（警告但照常提交，
        # 与服务端前端行为一致），None=探测不到（跳过记录，维持原行为）
        if validate_status == 3:
            plan["validate"] = "校验通过（/work/validate status=3）"
        elif validate_status == 0:
            plan.setdefault("warnings", []).append(
                "/work/validate 返回 status=0：提交前校验未通过，仍尝试提交")
        pause()
    try:
        resp = sess.post(url, fields, headers={
            "Referer": page.url,
            "Origin": "https://mooc1.chaoxing.com",
            "X-Requested-With": "XMLHttpRequest",
        })
    except RequestUncertain as exc:
        plan["pendingPath"] = _save_pending(page, plan)
        raise SubmissionUncertain(str(exc), method=exc.method, url=exc.url,
                                  response=exc.response, cause=exc, plan=plan) from exc
    try:
        payload = resp.json()
    except ValueError:
        plan["pendingPath"] = _save_pending(page, plan)
        raise SubmissionUncertain(
            f"提交接口返回非 JSON（HTTP {resp.status_code}），结果不确定，未自动重试",
            url=url, response=resp, plan=plan)
    plan["response"] = payload
    if not isinstance(payload, dict) or "status" not in payload:
        plan["pendingPath"] = _save_pending(page, plan)
        raise SubmissionUncertain("提交响应缺少明确状态，结果不确定，未自动重试",
                                  url=url, response=resp, plan=plan)
    status = payload["status"]
    if not isinstance(status, (bool, int)) or status not in (0, 1):
        plan["pendingPath"] = _save_pending(page, plan)
        raise SubmissionUncertain("提交响应状态格式未知，未自动重试",
                                  url=url, response=resp, plan=plan)
    if not status:
        raise SubmitRejected(
            f"提交被拒绝：{payload.get('msg') or payload.get('message') or payload}")
    # 写进去了：本地 pending 计划没用了（GC），作业列表状态也已变，缓存作废
    clear_pending(page)
    if hasattr(sess, "invalidate_homework_cache"):
        if page.course_id and page.class_id:
            sess.invalidate_homework_cache({"courseid": page.course_id,
                                            "clazzid": page.class_id})
        else:
            sess.invalidate_homework_cache()
    return plan

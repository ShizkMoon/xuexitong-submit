# -*- coding: utf-8 -*-
"""数据结构与日志：所有模块共享的纯值对象。"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field


class Logger:
    """三级日志：默认只打关键步骤，--verbose 加细节，--quiet 只剩错误。

    进度写 stderr、数据写 stdout，管道里 `xxsubmit probe ... > page.json` 不被污染。
    """

    verbose: bool = False
    quiet: bool = False

    def step(self, msg: str) -> None:
        if not self.quiet:
            print(f"· {msg}", file=sys.stderr)

    def debug(self, msg: str) -> None:
        if self.verbose and not self.quiet:
            print(f"  [debug] {msg}", file=sys.stderr)

    def warn(self, msg: str) -> None:
        print(f"! {msg}", file=sys.stderr)

    def error(self, msg: str) -> None:
        print(f"✗ {msg}", file=sys.stderr)


LOG = Logger()


@dataclass
class Question:
    """作答页里的一道题。qid 同时是表单字段名 answertype{qid}/answer{qid} 的后缀。"""

    qid: str
    number: int          # 页内顺序，1 起
    type_name: str       # 页面 typeName 属性，如「简答题」
    answer_type: str     # 题型代码：简答=4 论述=6 单选=0 多选=1 填空=2 判断=3 编程=9
    stem_html: str = ""
    options: list[tuple[str, str]] = field(default_factory=list)  # (字母, 选项文本)
    children: list[Question] = field(default_factory=list)
    audio: list[dict] = field(default_factory=list)  # {objectid, filename}

    @property
    def is_text_answer(self) -> bool:
        """简答/论述走富文本编辑器，是 --text 能直接填的题型。"""
        return self.answer_type in ("4", "6")

    @property
    def is_choice(self) -> bool:
        """客观题：单选/多选/判断，答案是选项字母（判断可能直接是 true/false）。"""
        return self.answer_type in ("0", "1", "3")

    @property
    def stem_text(self) -> str:
        from .session import strip_tags

        return strip_tags(self.stem_html)

    @property
    def options_text(self) -> str:
        """选项拼成一行一条（题库接口的 ${options} 占位符用）。"""
        return "\n".join(f"{letter}. {text}" if letter else text
                         for letter, text in self.options)


@dataclass
class Answer:
    """一道题的作答内容。value 填 answer{qid}，blanks 填 answerEditor{qid}{n}。"""

    qid: str
    value: str = ""
    type_override: str = ""            # 覆盖页面 answertype{qid}（--answer-json 的 type）
    blanks: dict[int, str] = field(default_factory=dict)
    planned_attachments: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return (not self.value.strip()
                and not any(v.strip() for v in self.blanks.values())
                and not self.planned_attachments)


@dataclass
class UploadContext:
    """附件上传凭据：全部来自作答页，换作业要重新抓（enc 与页面绑定）。"""

    endpoint: str        # https://mooc1.chaoxing.com/upload-ans/ueditorupload/attachment
    enc: str
    timestamp: str
    user_id: str
    upload_type: str     # work
    referer: str         # 作答页 URL，上传接口要校验来源

    def query(self) -> dict:
        return {"uploadtype": self.upload_type, "source": "1",
                "enc2": self.enc, "t": self.timestamp, "uid": self.user_id}


@dataclass
class DoworkPage:
    """作答页（work/dowork）解析结果。"""

    url: str
    title: str
    action_url: str                       # addStudentWorkNewWeb 绝对地址（含 token/totalQuestionNum）
    form_fields: list[tuple[str, str]]    # 表单内 name= 隐藏域，保持页面顺序
    questions: list[Question]
    upload: UploadContext
    hidden: dict[str, str] = field(default_factory=dict)  # 全部 hidden id→value
    raw_html: str = ""                                   # 原始 HTML（probe --save-html 用）
    _qid_index: dict[str, Question] = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self._qid_index = {q.qid: q for q in self.questions}

    def question(self, qid: str) -> Question | None:
        return self._qid_index.get(qid)

    def field(self, name: str, default: str = "") -> str:
        for k, v in self.form_fields:
            if k == name:
                return v
        return self.hidden.get(name, default)

    @property
    def course_id(self) -> str:
        return self.field("courseId")

    @property
    def class_id(self) -> str:
        return self.field("classId")

    @property
    def cpi(self) -> str:
        return self.field("cpi")

    @property
    def work_id(self) -> str:
        return self.field("workRelationId")

    @property
    def answer_id(self) -> str:
        return self.field("workAnswerId")

    @property
    def standard_enc(self) -> str:
        return self.field("standardEnc")

    @property
    def enc_work(self) -> str:
        return self.field("enc_work")

    @property
    def total_question_num(self) -> str:
        return self.field("totalQuestionNum")

    # question() replaced by __post_init__ + _qid_index above


@dataclass
class UploadResult:
    """一次附件上传的结果。embed_html 可直接拼进简答题答案。"""

    original: str
    objectid: str
    object_id_enc: str
    url: str
    size: int
    file_type: str
    embed_html: str
    is_image: bool

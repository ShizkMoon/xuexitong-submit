# -*- coding: utf-8 -*-
"""作答页解析与答案编码的单元测试（不联网）。

用一段合成 dowork 页覆盖三类题型：单选、多选、填空（两个空），
断言 payload 里的字段名全部来自页面 name= 控件。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xuexitong_submit.models import Answer, Question
from xuexitong_submit.pages import parse_dowork
from xuexitong_submit.submit import (assemble_answers, build_request,
                                     encode_choice, editor_field)

PAGE_HTML = """<html><body>
<input type="hidden" id="answertype111" value="0">
<input type="hidden" id="answertype222" value="1">
<input type="hidden" id="answertype333" value="2">
<input type="hidden" id="answertype444" value="3">
<form id="submitForm" action="/mooc-ans/work/addStudentWorkNewWeb?token=abc">
  <input type="hidden" name="courseId" value="11">
  <input type="hidden" name="classId" value="22">
  <input type="hidden" name="cpi" value="33">
  <input type="hidden" name="workRelationId" value="44">
  <input type="hidden" name="workAnswerId" value="55">
  <input type="hidden" name="standardEnc" value="enc-work">
  <input type="hidden" name="enc_work" value="ework">
  <input type="hidden" name="totalQuestionNum" value="tn">
  <input type="hidden" name="pyFlag" value="">
  <input type="hidden" name="answerwqbid" value="">

  <div id="question111" typeName="单选题">
    <h3 class="mark_name colorDeep">1. <span class="colorShallow">(单选题)</span>
      <p>pick one</p></h3>
    <ul class="mark_letter colorDeep">
      <li>A. <p>alpha</p></li>
      <li>B. <p>beta</p></li>
    </ul>
  </div>

  <div id="question222" typeName="多选题">
    <h3 class="mark_name colorDeep">2. <span class="colorShallow">(多选题)</span>
      <p>pick many</p></h3>
    <ul class="mark_letter colorDeep">
      <li>A. <p>red</p></li>
      <li>B. <p>green</p></li>
      <li>C. <p>blue</p></li>
      <li>D. <p>black</p></li>
    </ul>
  </div>

  <div id="question333" typeName="填空题">
    <h3 class="mark_name colorDeep">3. <span class="colorShallow">(填空题)</span>
      <p>fill two blanks</p></h3>
    <input type="text" name="answerEditor3331" value="">
    <input type="text" name="answerEditor3332" value="">
  </div>

  <div id="question444" typeName="判断题">
    <h3 class="mark_name colorDeep">4. <span class="colorShallow">(判断题)</span>
      <p>true or false</p></h3>
  </div>

  <input type="hidden" name="answertype111" value="0">
  <input type="hidden" name="answertype222" value="1">
  <input type="hidden" name="answertype333" value="2">
  <input type="hidden" name="answertype444" value="3">
</form>
</body></html>"""

PAGE_URL = "https://mooc1.chaoxing.com/mooc-ans/mooc2/work/dowork?workId=44"


def make_page():
    return parse_dowork(PAGE_HTML, PAGE_URL)


class ParseOptionsTest(unittest.TestCase):
    def test_options_letters_and_text(self):
        page = make_page()
        self.assertEqual(page.question("111").options,
                         [("A", "alpha"), ("B", "beta")])
        self.assertEqual(len(page.question("222").options), 4)

    def test_current_choice_rows_preserve_letters_and_nested_text(self):
        old = """<ul class="mark_letter colorDeep">
      <li>A. <p>alpha</p></li>
      <li>B. <p>beta</p></li>
    </ul>"""
        current = """<div class="stem_answer qtDetail">
      <div class="clearfix answerBg workTextWrap">
        <span class="choice111 num_option fl">A</span>
        <div class="fl answer_p"><p>alpha <strong>&amp; omega</strong></p></div>
      </div>
      <div class="clearfix answerBg workTextWrap">
        <span class="choice111 num_option fl">B</span>
        <div class="fl answer_p"><p>beta</p><p>second line</p></div>
      </div>
    </div>"""
        page = parse_dowork(PAGE_HTML.replace(old, current), PAGE_URL)
        self.assertEqual(page.question("111").options,
                         [("A", "alpha & omega"), ("B", "beta second line")])

    def test_answer_type_from_hidden(self):
        page = make_page()
        self.assertEqual(page.question("111").answer_type, "0")
        self.assertEqual(page.question("333").answer_type, "2")
        self.assertTrue(page.question("444").is_choice)

    def test_editor_field_split(self):
        page = make_page()
        self.assertEqual(editor_field(page, "answerEditor3331"), ("333", 1))
        self.assertEqual(editor_field(page, "answerEditor3332"), ("333", 2))
        self.assertIsNone(editor_field(page, "answerEditor9999"))


class EncodeChoiceTest(unittest.TestCase):
    def test_single_letter(self):
        page = make_page()
        self.assertEqual(encode_choice(page.question("111"), "B"), "B")

    def test_option_text_maps_to_letter(self):
        page = make_page()
        self.assertEqual(encode_choice(page.question("111"), "beta"), "B")

    def test_multi_joins_without_separator(self):
        page = make_page()
        self.assertEqual(encode_choice(page.question("222"), "A,D"), "AD")
        self.assertEqual(encode_choice(page.question("222"), "DCA"), "ACD")

    def test_judge_words(self):
        page = make_page()
        self.assertEqual(encode_choice(page.question("444"), "对"), "true")
        self.assertEqual(encode_choice(page.question("444"), "错"), "false")


class BuildRequestTest(unittest.TestCase):
    def test_choice_answer_lands_in_page_fields(self):
        page = make_page()
        answers = {"111": Answer(qid="111", value="A")}
        url, fields = build_request(page, answers)
        self.assertIn("formType=post", url)
        self.assertIn(("answertype111", "0"), fields)
        self.assertIn(("answer111", "A"), fields)
        # 未作答的题保持页面原值，不凭空造答案字段
        self.assertNotIn("answer222", dict(fields))

    def test_type_override_wins(self):
        page = make_page()
        answers = {"111": Answer(qid="111", value="A", type_override="1")}
        _, fields = build_request(page, answers)
        self.assertIn(("answertype111", "1"), fields)

    def test_existing_answer_input_is_sent_once_in_either_order(self):
        type_input = '<input type="hidden" name="answertype111" value="0">'
        answer_input = '<input type="hidden" name="answer111" value="">'
        for controls in (answer_input + type_input, type_input + answer_input):
            with self.subTest(controls=controls):
                page = parse_dowork(PAGE_HTML.replace(type_input, controls), PAGE_URL)
                _, fields = build_request(page, {"111": Answer(qid="111", value="B")})
                self.assertEqual([value for name, value in fields
                                  if name == "answer111"], ["B"])

    def test_blank_editors_filled(self):
        page = make_page()
        answers = {"333": Answer(qid="333", blanks={1: "main", 2: "argv"})}
        _, fields = build_request(page, answers)
        self.assertIn(("answerEditor3331", "main"), fields)
        self.assertIn(("answerEditor3332", "argv"), fields)

    def test_temp_save_sets_pyflag(self):
        page = make_page()
        url, fields = build_request(page, {"111": Answer(qid="111", value="A")},
                                    mode="temp-save")
        self.assertIn("pyFlag=1", url)
        self.assertIn(("pyFlag", "1"), fields)


class AssembleAnswersTest(unittest.TestCase):
    def test_choice_and_blank_pairs(self):
        page = make_page()
        answers = assemble_answers(
            None, page, choices=["111=A", "222=A,C"],
            blanks=["333.1=main", "333.2=argv"])
        self.assertEqual(answers["111"].value, "A")
        self.assertEqual(answers["222"].value, "AC")
        self.assertEqual(answers["333"].blanks, {1: "main", 2: "argv"})

    def test_answer_json_inline_with_type(self):
        page = make_page()
        answers = assemble_answers(
            None, page, answer_json='{"444": {"type": 3, "answer": "true"}}')
        self.assertEqual(answers["444"].value, "true")
        self.assertEqual(answers["444"].type_override, "3")

    def test_single_blank_answer_goes_to_first_editor(self):
        page = make_page()
        answers = assemble_answers(None, page, blanks=["333=only"])
        self.assertEqual(answers["333"].blanks, {1: "only"})

    def test_unknown_qid_rejected(self):
        page = make_page()
        with self.assertRaises(ValueError):
            assemble_answers(None, page, choices=["999=A"])

    def test_bad_pair_rejected(self):
        page = make_page()
        with self.assertRaises(ValueError):
            assemble_answers(None, page, choices=["111"])


class QuestionHelpersTest(unittest.TestCase):
    def test_options_text(self):
        q = Question(qid="1", number=1, type_name="单选题", answer_type="0",
                     options=[("A", "alpha"), ("B", "beta")])
        self.assertEqual(q.options_text, "A. alpha\nB. beta")


if __name__ == "__main__":
    unittest.main()

# -*- coding: utf-8 -*-
"""Offline reliability regression tests: never contact the learning platform."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from xuexitong_submit.answerer import Answerer, AnswererEntry
from xuexitong_submit.models import Answer, DoworkPage, Question
from xuexitong_submit.session import (
    ChaoxingClient, RequestUncertain, XxtSession, request_with_retry,
)
from xuexitong_submit.submit import (
    AnswerValidationError, SubmissionUncertain, assemble_answers, build_request,
    submit_work, validate_answers,
)


def response(status=200, body='{"status":true}'):
    result = requests.Response()
    result.status_code = status
    result.url = "https://example.invalid/work"
    result.headers["Content-Type"] = "application/json"
    result._content = body.encode("utf-8")
    return result


def choice(qid="q1", answer_type="0"):
    return Question(qid, 1, "choice", answer_type, "<p>same question</p>",
                    [("A", "alpha"), ("B", "beta")])


def page_for(questions):
    return DoworkPage(
        url="https://example.invalid/dowork", title="offline",
        action_url="https://example.invalid/submit?token=test",
        form_fields=[(f"answertype{q.qid}", q.answer_type) for q in questions],
        questions=questions, upload=None,
    )


def combined():
    return Question("parent", 1, "combined", "19",
                    children=[choice("child-one"), choice("child-two", "1")])


class TransportReliabilityTests(unittest.TestCase):
    @patch("xuexitong_submit.session.time.sleep")
    def test_safe_get_retries_network_and_5xx(self, sleep):
        client = Mock()
        client.get.side_effect = [
            requests.ConnectionError("offline"), response(503), response()]
        self.assertEqual(request_with_retry(client, "GET", "https://example.invalid").status_code, 200)
        self.assertEqual(client.get.call_count, 3)

    def test_post_network_and_5xx_never_replayed(self):
        for outcome in (requests.Timeout("offline"), response(503), response(307)):
            with self.subTest(outcome=type(outcome).__name__):
                client = Mock()
                client.post.side_effect = [outcome]
                with self.assertRaises(RequestUncertain):
                    request_with_retry(client, "POST", "https://example.invalid",
                                       retries=9, data={"answer": "A"})
                self.assertEqual(client.post.call_count, 1)
                self.assertFalse(client.post.call_args.kwargs["allow_redirects"])

    def test_session_timeout_reaches_both_methods(self):
        client = Mock()
        client.get.return_value = client.post.return_value = response()
        sess = XxtSession(client, timeout=7.25)
        sess.get("https://example.invalid")
        sess.post("https://example.invalid", [])
        self.assertEqual(client.get.call_args.kwargs["timeout"], 7.25)
        self.assertEqual(client.post.call_args.kwargs["timeout"], 7.25)
        sess.get("https://example.invalid", timeout=2)
        self.assertEqual(client.get.call_args.kwargs["timeout"], 2)
        self.assertEqual(client.timeout, 7.25)

    def test_known_client_bypasses_relogin_and_adapter_retries(self):
        client = ChaoxingClient.__new__(ChaoxingClient)
        client.session = requests.Session()
        client.session.mount("https://", HTTPAdapter(max_retries=Retry(
            total=2, status_forcelist=[503], allowed_methods={"GET", "POST"})))
        client.post = Mock(side_effect=AssertionError("must bypass relogin wrapper"))
        seen = []

        def send(adapter, request, **kwargs):
            seen.append((adapter.max_retries.total, request.method))
            return response(503)

        with patch.object(HTTPAdapter, "send", send):
            with self.assertRaises(RequestUncertain):
                request_with_retry(client, "POST", "https://example.invalid", data={})
        self.assertEqual(seen, [(0, "POST")])
        client.post.assert_not_called()
        client.session.close()

    def test_streamed_get_does_not_buffer_media_for_login_probe(self):
        class StreamingResponse:
            status_code = 200
            headers = {"Content-Type": "audio/mpeg"}
            url = "https://s1.ananas.chaoxing.com/test.mp3"

            @property
            def text(self):
                raise AssertionError("streaming response must not be decoded")

        client = ChaoxingClient.__new__(ChaoxingClient)
        client.session = Mock()
        client.session.get.return_value = StreamingResponse()
        client.get = Mock(side_effect=AssertionError("login body probe must be bypassed"))
        sess = XxtSession(client, timeout=7)
        result = sess.get(StreamingResponse.url, stream=True)
        self.assertIsInstance(result, StreamingResponse)
        client.get.assert_not_called()
        self.assertTrue(client.session.get.call_args.kwargs["stream"])


class CacheReliabilityTests(unittest.TestCase):
    def test_key_covers_type_ordered_options_and_children(self):
        q = choice()
        key = Answerer.cache_key(q)
        self.assertRegex(key, r"^v2:sha256:[a-f0-9]{64}$")
        q.options.reverse()
        self.assertNotEqual(key, Answerer.cache_key(q))
        q.options.reverse()
        q.answer_type = "1"
        self.assertNotEqual(key, Answerer.cache_key(q))
        parent = combined()
        key = Answerer.cache_key(parent)
        parent.children[1].options.reverse()
        self.assertNotEqual(key, Answerer.cache_key(parent))
        key = Answerer.cache_key(parent)
        parent.children[1].qid = "new-child-id"
        self.assertNotEqual(key, Answerer.cache_key(parent))

    def test_reordered_options_query_cannot_reuse_cached_letter(self):
        with tempfile.TemporaryDirectory() as directory:
            question = choice()
            answerer = Answerer([AnswererEntry("offline", "https://example.invalid")],
                                cache_path=Path(directory) / "cache.json", use_cache=True)
            with patch.object(answerer, "_ask", side_effect=["A", "B"]) as ask:
                self.assertEqual(answerer.query(question)[0], "A")
                question.options.reverse()
                self.assertEqual(answerer.query(question)[0], "B")
            self.assertEqual(ask.call_count, 2)

    def test_old_stem_cache_is_not_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            path.write_text(json.dumps({"same question": {"answer": "B"}}), encoding="utf-8")
            answerer = Answerer([], cache_path=path, use_cache=True)
            self.assertIsNone(answerer.query(choice()))

    def test_failed_atomic_replace_preserves_old_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cache.json"
            path.write_text('{"old":"intact"}', encoding="utf-8")
            answerer = Answerer([], cache_path=path, use_cache=True)
            answerer._cache = {"new": "answer"}
            with patch("xuexitong_submit.answerer.os.replace", side_effect=OSError("offline")):
                with self.assertRaises(OSError):
                    answerer._save_cache()
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"old": "intact"})
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])


class SubmissionReliabilityTests(unittest.TestCase):
    def test_formal_partial_answers_fail_before_any_request(self):
        page = page_for([choice(), choice("q2")])
        sess = Mock()
        with self.assertRaises(AnswerValidationError) as caught:
            submit_work(sess, page, {"q1": Answer("q1", "A")})
        self.assertTrue(any("q2" in item for item in caught.exception.issues))
        self.assertEqual(sess.mock_calls, [])

    def test_empty_text_html_and_missing_blank_rejected(self):
        page = page_for([Question("text", 1, "text", "4")])
        self.assertTrue(validate_answers(page, {"text": Answer("text", "<p>&nbsp;</p>")}))
        page = page_for([Question("blank", 1, "blank", "2")])
        page.form_fields.extend([("answerEditorblank1", ""), ("answerEditorblank2", "")])
        issues = validate_answers(page, {"blank": Answer("blank", blanks={1: "one"})})
        self.assertTrue(any("第 2 空" in issue for issue in issues))

    def test_invalid_letters_and_multiple_single_choices_rejected(self):
        page = page_for([choice()])
        for value in ("C", "AB", "not-an-option"):
            with self.subTest(value=value):
                answers = assemble_answers(None, page, choices=["q1=" + value])
                self.assertTrue(validate_answers(page, answers))

    def test_temp_save_accepts_partial_but_rejects_invalid_provided(self):
        page = page_for([choice(), choice("q2")])
        sess = Mock()
        sess.post.return_value = response()
        result = submit_work(sess, page, {"q1": Answer("q1", "A")}, mode="temp-save")
        self.assertTrue(result["valid"])
        self.assertTrue(result["validationIssues"])
        sess.post.assert_called_once()
        with self.assertRaises(AnswerValidationError):
            submit_work(sess, page, {"q1": Answer("q1", "Z")}, mode="temp-save")
        self.assertEqual(sess.post.call_count, 1)

    def test_dry_run_reports_issues_and_never_uploads(self):
        text_question = Question("text", 1, "text", "4")
        page = page_for([text_question, choice()])
        with patch("xuexitong_submit.submit._upload_one",
                   side_effect=AssertionError("dry run must not upload")):
            answers = assemble_answers(
                None, page, attachments=["local.txt"], dry_run=True,
                answer_json='{"text":{"attach":["second.txt"]}}')
            result = submit_work(None, page, answers, dry_run=True)
        self.assertFalse(result["valid"])
        self.assertEqual(result["plannedAttachments"]["text"], ["second.txt", "local.txt"])
        self.assertTrue(any("q1" in item for item in result["validationIssues"]))

    def test_no_answers_dry_run_reports_missing(self):
        page = page_for([choice()])
        answers = assemble_answers(None, page, dry_run=True)
        result = submit_work(None, page, answers, dry_run=True)
        self.assertFalse(result["valid"])
        self.assertTrue(result["validationIssues"])

    def test_formal_attachment_assembly_still_uploads(self):
        page = page_for([Question("text", 1, "text", "4")])
        uploaded = Mock(embed_html='<a href="/attachment">file</a>')
        with patch("xuexitong_submit.submit._upload_one", return_value=uploaded) as upload:
            answers = assemble_answers(None, page, attachments=["local.txt"])
        upload.assert_called_once_with(None, page, "local.txt")
        self.assertIn("/attachment", answers["text"].value)
        self.assertEqual(answers["text"].planned_attachments, [])

    def test_submission_uncertain_preserves_request_plan(self):
        page = page_for([choice()])
        sess = Mock()
        sess.post.side_effect = RequestUncertain("uncertain", url=page.action_url)
        with patch("xuexitong_submit.submit.check_submit_allowed"), patch(
                "xuexitong_submit.submit.pause"):
            with self.assertRaises(SubmissionUncertain) as caught:
                submit_work(sess, page, {"q1": Answer("q1", "A")})
        self.assertEqual(caught.exception.plan["questions"], ["q1"])
        sess.post.assert_called_once()

    def test_non_json_success_is_uncertain(self):
        page = page_for([choice()])
        sess = Mock()
        sess.post.return_value = response(200, "<html>unknown</html>")
        with self.assertRaises(SubmissionUncertain):
            submit_work(sess, page, {"q1": Answer("q1", "A")}, mode="temp-save")

    def test_truthy_unknown_status_does_not_claim_success(self):
        page = page_for([choice()])
        sess = Mock()
        sess.post.return_value = response(200, '{"status":"false"}')
        with self.assertRaises(SubmissionUncertain):
            submit_work(sess, page, {"q1": Answer("q1", "A")}, mode="temp-save")
        sess.post.assert_called_once()


class CombinedReliabilityTests(unittest.TestCase):
    def test_mapping_and_native_json_keep_native_schema(self):
        page = page_for([combined()])
        native = [{"child-one": {"type": 0, "answer": "A"},
                   "child-two": {"type": 1, "answer": "AB"}}]
        for raw in ({"answer": {"child-one": "A", "child-two": "A,B"}},
                    json.dumps(native)):
            with self.subTest(raw=raw):
                answers = assemble_answers(None, page, answer_json=json.dumps({"parent": raw}))
                value = dict(build_request(page, answers)[1])["answerparent"]
                self.assertEqual(json.loads(value), native)
                self.assertFalse(value.startswith("<p>"))
                self.assertEqual(validate_answers(page, answers), [])

    def test_direct_native_answer_is_supported(self):
        page = page_for([combined()])
        native = [{"child-one": {"type": 0, "answer": "A"},
                   "child-two": {"type": 1, "answer": "B"}}]
        answers = {"parent": Answer("parent", json.dumps(native))}
        self.assertEqual(validate_answers(page, answers), [])
        self.assertEqual(json.loads(dict(build_request(page, answers)[1])["answerparent"]), native)

    def test_combined_judgment_uses_native_boolean(self):
        question = combined()
        question.children = [Question("child-one", 1, "判断题", "3")]
        page = page_for([question])
        answers = assemble_answers(None, page, answer_json=json.dumps(
            {"parent": {"answer": {"child-one": "true"}}}))
        payload = json.loads(dict(build_request(page, answers)[1])["answerparent"])
        self.assertIs(payload[0]["child-one"]["answer"], True)
        self.assertEqual(validate_answers(page, answers), [])

    def test_all_children_validated_and_incomplete_save_allowed(self):
        page = page_for([combined()])
        answers = assemble_answers(None, page, answer_json=json.dumps(
            {"parent": {"answer": {"child-one": "Z"}}}))
        issues = validate_answers(page, answers)
        self.assertTrue(any("child-one" in issue for issue in issues))
        self.assertTrue(any("child-two" in issue for issue in issues))
        self.assertTrue(validate_answers(page, answers, allow_incomplete=True))
        answers = assemble_answers(None, page, answer_json=json.dumps(
            {"parent": {"answer": {"child-one": "A"}}}))
        self.assertEqual(validate_answers(page, answers, allow_incomplete=True), [])

    def test_unknown_child_and_type_override_rejected(self):
        page = page_for([combined()])
        for raw in ({"unknown": "A"},
                    [{"child-one": {"type": 1, "answer": "A"}}]):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                assemble_answers(None, page, answer_json=json.dumps(
                    {"parent": {"answer": raw}}))


if __name__ == "__main__":
    unittest.main()

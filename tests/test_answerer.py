# -*- coding: utf-8 -*-
"""题库模块测试：handler 子集求值、占位符替换、HTTP 查询、本地缓存。

HTTP 用进程内的 ThreadingHTTPServer（127.0.0.1 随机端口），不依赖外网。
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from xuexitong_submit.answerer import (Answerer, AnswererEntry, eval_handler,
                                       handler_to_answer, load_answerers)
from xuexitong_submit.models import Question

RES = {"code": 200,
       "data": [{"answer": "A"}, {"answer": "B"}],
       "question": {"answer": "X"}}


class HandlerTest(unittest.TestCase):
    def test_first_item(self):
        self.assertEqual(handler_to_answer(eval_handler("res => res.data[0].answer", RES)), "A")

    def test_map_answers(self):
        self.assertEqual(handler_to_answer(eval_handler("res => res.data.map(r => r.answer)", RES)),
                         "A\nB")

    def test_ternary_on_code(self):
        self.assertEqual(handler_to_answer(eval_handler(
            "res => res.code === 200 ? res.data[0].answer : ''", RES)), "A")
        self.assertEqual(handler_to_answer(eval_handler(
            "res => res.code === 500 ? res.data : []", RES)), "")

    def test_function_body(self):
        self.assertEqual(handler_to_answer(eval_handler(
            "function (res) { return res.question.answer }", RES)), "X")

    def test_filter_and_join(self):
        self.assertEqual(handler_to_answer(eval_handler(
            "res => res.data.filter(r => r.answer === 'B').map(r => r.answer)", RES)), "B")

    def test_unsupported_syntax_raises(self):
        with self.assertRaises(ValueError):
            eval_handler("res => { let x = 1; return x }", RES)
        with self.assertRaises(ValueError):
            eval_handler("res => res.data.forEach(x => x)", RES)


class _MockHandler(BaseHTTPRequestHandler):
    """把请求里的 q 字段当成题干，含 alpha 就返回 A。"""

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        title = (form.get("q") or [""])[0]
        body = json.dumps({"code": 200,
                           "data": [{"answer": "A" if "alpha" in title else ""}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _question(stem: str, options=()) -> Question:
    return Question(qid="1", number=1, type_name="单选题", answer_type="0",
                    stem_html=f"<p>{stem}</p>", options=list(options))


class QueryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _answerer(self, cache_path=None, use_cache=False):
        entry = AnswererEntry(
            name="mock",
            url=f"http://127.0.0.1:{self.port}/lookup",
            method="POST",
            data={"q": "${title}", "opts": "${options}", "type": "${type}"},
            handler="res => res.data[0].answer",
        )
        return Answerer(entries=[entry], use_cache=use_cache,
                        cache_path=cache_path or Path(tempfile.gettempdir()) / "unused.json")

    def test_hit_uses_title_placeholder(self):
        hit = self._answerer().query(_question("alpha beta"))
        self.assertEqual(hit, ("A", "mock"))

    def test_miss_returns_none(self):
        self.assertIsNone(self._answerer().query(_question("zzz")))

    def test_cache_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "answer_cache.json"
            first = self._answerer(path, use_cache=True).query(_question("alpha gamma"))
            self.assertEqual(first, ("A", "mock"))
            self.assertTrue(path.exists())
            cached = self._answerer(path, use_cache=True).query(_question("alpha gamma"))
            self.assertEqual(cached[0], "A")
            self.assertIn("缓存", cached[1])

    def test_load_config_file(self):
        cfg = [{"name": "mock",
                "url": f"http://127.0.0.1:{self.port}/lookup",
                "method": "POST",
                "headers": {"Content-Type": "application/x-www-form-urlencoded"},
                "data": {"q": "${title}"},
                "handler": "res => res.data[0].answer"}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "answerer.json"
            path.write_text(json.dumps(cfg), encoding="utf-8")
            answerer = load_answerers(str(path))
        self.assertEqual(answerer.query(_question("alpha delta")), ("A", "mock"))


if __name__ == "__main__":
    unittest.main()

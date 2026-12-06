#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本地 mock 题库：按题干关键词回答案，用来端到端验证 answer / submit --auto。

    python tests/mock_answerer.py --port 8765 --bank tests/mock_bank.json

请求体是表单（q=题干），响应是 {"code":200,"data":[{"answer":"..."}]}，
与真实题库（如 OCS 公共题库）的结构一致，便于用同一个 handler 验证。
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

DEFAULT_BANK = Path(__file__).with_name("mock_bank.json")


class Handler(BaseHTTPRequestHandler):
    bank: dict[str, str] = {}

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        title = (form.get("q") or [""])[0]
        answer = next((v for k, v in self.bank.items() if k and k in title), "")
        body = json.dumps({"code": 200, "data": [{"answer": answer}]},
                          ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        print("· " + fmt % args)


def main() -> int:
    ap = argparse.ArgumentParser(description="本地 mock 题库")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--bank", default=str(DEFAULT_BANK))
    args = ap.parse_args()
    Handler.bank = json.loads(Path(args.bank).read_text(encoding="utf-8"))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"mock 题库已启动：http://127.0.0.1:{args.port}/lookup"
          f"（{len(Handler.bank)} 条）")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

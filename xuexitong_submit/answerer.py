# -*- coding: utf-8 -*-
"""题库查询：实现 OCS AnswererWrapper 的配置协议（不依赖 OCS npm 包）。

配置是一组 {name, url, method, headers, data, handler}：

  data 里的字符串占位符在请求前替换：
    ${title}   题干纯文本
    ${options} 选项，一行一个（"A. engage"）
    ${type}    题型名（"单选题"）
    ${images}  题干图片地址（作业作答页是纯文本，恒为空串）

  handler 是 JS 表达式字符串，对响应 JSON 求值，如：
    res => res.data.answer
    res => res.data.map(r => r.answer)
    res => res.code === 200 ? res.data[0].answer : ""
    function (res) { return res.data[0].answer }
  只支持这个子集（成员/下标/调用/三元/逻辑/比较/数组/箭头函数/模板外的字符串），
  超出子集时明确报错而不是静默返回空。
"""

from __future__ import annotations

import json
import hashlib
import os
import re
import tempfile
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import requests

from .models import LOG, Question

CACHE_PATH = Path.home() / ".xxsubmit" / "answer_cache.json"
_CACHE_TTL = 7 * 86400   # 题库缓存 7 天过期：题库答案会被修正，陈旧命中比 miss 更坑
DEFAULT_TIMEOUT = 15.0
DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


# ---------------------------------------------------------------- handler 求值

class HandlerError(ValueError):
    """handler 里出现了不支持的 JS 语法。"""


@dataclass
class _Func:
    params: list[str]
    body: tuple


TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")
  | (?P<id>[A-Za-z_$][\w$]*)
  | (?P<op>===|!==|==|!=|>=|<=|&&|\|\||=>|[-+*/%!<>=?:.,\[\](){};])
""", re.VERBOSE)


def _tokenize(src: str) -> list[tuple[str, str]]:
    out, pos = [], 0
    while pos < len(src):
        m = TOKEN_RE.match(src, pos)
        if not m:
            raise HandlerError(f"handler 里有不支持的字符：{src[pos:pos + 20]!r}")
        pos = m.end()
        kind = m.lastgroup
        if kind != "ws":
            out.append((kind, m.group()))
    out.append(("eof", ""))
    return out


class _Parser:
    """递归下降：只覆盖 handler 里真实出现的表达式形态。"""

    def __init__(self, tokens):
        self.t = tokens
        self.i = 0

    def peek(self, offset: int = 0):
        return self.t[min(self.i + offset, len(self.t) - 1)]

    def take(self, value: str | None = None):
        tok = self.t[self.i]
        if value is not None and tok[1] != value:
            raise HandlerError(f"handler 语法错误：期望 {value!r}，实际 {tok[1]!r}")
        self.i += 1
        return tok

    def parse(self):
        node = self.expr()
        if self.peek()[0] != "eof":
            raise HandlerError(f"handler 语法错误：多余的内容 {self.peek()[1]!r}")
        return node

    def expr(self):
        cond = self.logical_or()
        if self.peek()[1] == "?":
            self.take("?")
            a = self.expr()
            self.take(":")
            b = self.expr()
            return ("cond", cond, a, b)
        return cond

    def logical_or(self):
        node = self.logical_and()
        while self.peek()[1] == "||":
            self.take()
            node = ("bin", "||", node, self.logical_and())
        return node

    def logical_and(self):
        node = self.equality()
        while self.peek()[1] == "&&":
            self.take()
            node = ("bin", "&&", node, self.equality())
        return node

    def equality(self):
        node = self.relational()
        while self.peek()[1] in ("==", "===", "!=", "!=="):
            op = self.take()[1]
            node = ("bin", op, node, self.relational())
        return node

    def relational(self):
        node = self.additive()
        while self.peek()[1] in ("<", ">", "<=", ">="):
            op = self.take()[1]
            node = ("bin", op, node, self.additive())
        return node

    def additive(self):
        node = self.multiplicative()
        while self.peek()[1] in ("+", "-"):
            op = self.take()[1]
            node = ("bin", op, node, self.multiplicative())
        return node

    def multiplicative(self):
        node = self.unary()
        while self.peek()[1] in ("*", "/", "%"):
            op = self.take()[1]
            node = ("bin", op, node, self.unary())
        return node

    def unary(self):
        if self.peek()[1] in ("!", "-"):
            op = self.take()[1]
            return ("un", op, self.unary())
        return self.postfix()

    def postfix(self):
        node = self.primary()
        while True:
            tok = self.peek()
            if tok[1] == ".":
                self.take()
                node = ("member", node, self.take()[1])
            elif tok[1] == "[":
                self.take()
                idx = self.expr()
                self.take("]")
                node = ("index", node, idx)
            elif tok[1] == "(":
                self.take()
                args = []
                if self.peek()[1] != ")":
                    args.append(self.expr())
                    while self.peek()[1] == ",":
                        self.take()
                        args.append(self.expr())
                self.take(")")
                node = ("call", node, args)
            else:
                return node

    def _arrow_ahead(self) -> bool:
        """当前是 `x =>` 或 `(x, y) =>` 形态。"""
        if self.peek()[0] == "id" and self.peek(1)[1] == "=>":
            return True
        if self.peek()[1] == "(":
            j = self.i + 1
            while j < len(self.t) and self.t[j][1] not in (")", "eof"):
                if self.t[j][0] not in ("id",) and self.t[j][1] != ",":
                    return False
                j += 1
            return j + 1 < len(self.t) and self.t[j][1] == ")" and self.t[j + 1][1] == "=>"
        return False

    def _arrow(self):
        params = []
        if self.peek()[1] == "(":
            self.take("(")
            while self.peek()[1] != ")":
                params.append(self.take()[1])
                if self.peek()[1] == ",":
                    self.take()
            self.take(")")
        else:
            params.append(self.take()[1])
        self.take("=>")
        return ("func", params, self.expr())

    def primary(self):
        kind, value = self.peek()
        if self._arrow_ahead():
            return self._arrow()
        if value == "(":
            self.take()
            node = self.expr()
            self.take(")")
            return node
        if value == "[":
            self.take()
            items = []
            if self.peek()[1] != "]":
                items.append(self.expr())
                while self.peek()[1] == ",":
                    self.take()
                    if self.peek()[1] == "]":
                        break
                    items.append(self.expr())
            self.take("]")
            return ("arr", items)
        if value == "{":
            self.take()
            pairs = []
            while self.peek()[1] != "}":
                key = self.take()[1].strip("'\"")
                self.take(":")
                pairs.append((key, self.expr()))
                if self.peek()[1] == ",":
                    self.take()
            self.take("}")
            return ("obj", pairs)
        if kind == "str":
            self.take()
            return ("lit", _unquote(value))
        if kind == "num":
            self.take()
            return ("lit", float(value) if "." in value else int(value))
        if kind == "id":
            self.take()
            if value == "true":
                return ("lit", True)
            if value == "false":
                return ("lit", False)
            if value == "null":
                return ("lit", None)
            if value == "undefined":
                return ("lit", None)
            return ("id", value)
        raise HandlerError(f"handler 语法错误：意外的 {value!r}")


def _unquote(literal: str) -> str:
    body = literal[1:-1]
    return (body.replace("\\n", "\n").replace("\\t", "\t")
            .replace('\\"', '"').replace("\\'", "'").replace("\\\\", "\\"))


def _truthy(value) -> bool:
    if isinstance(value, (list, dict, str)):
        return len(value) > 0
    return bool(value)


def _get_member(obj, name: str):
    if isinstance(obj, dict):
        return obj.get(name)
    if isinstance(obj, (list, str)) and name == "length":
        return len(obj)
    return getattr(obj, name, None)


def _call_method(obj, name: str, args):
    if isinstance(obj, list):
        if name == "map":
            fn = args[0]
            return [_invoke(fn, [item, i]) for i, item in enumerate(obj)]
        if name == "filter":
            fn = args[0]
            return [item for i, item in enumerate(obj) if _truthy(_invoke(fn, [item, i]))]
        if name == "join":
            sep = args[0] if args else ","
            return sep.join("" if x is None else str(x) for x in obj)
        if name == "slice":
            return obj[int(args[0]):int(args[1]) if len(args) > 1 else None]
        if name == "includes":
            return args[0] in obj
        if name == "toString":
            return ",".join(str(x) for x in obj)
    if isinstance(obj, str):
        if name == "trim":
            return obj.strip()
        if name == "toLowerCase":
            return obj.lower()
        if name == "toUpperCase":
            return obj.upper()
        if name == "replace":
            return obj.replace(str(args[0]), str(args[1]) if len(args) > 1 else "")
        if name == "split":
            return obj.split(str(args[0])) if args else list(obj)
        if name == "includes":
            return str(args[0]) in obj
        if name == "toString":
            return obj
    if isinstance(obj, dict):
        if name == "toString":
            return json.dumps(obj, ensure_ascii=False)
    raise HandlerError(f"handler 用了不支持的调用 .{name}()")


def _invoke(fn, args):
    if not isinstance(fn, _Func):
        raise HandlerError("handler 里对非函数做了调用")
    env = dict(zip(fn.params, list(args) + [None] * len(fn.params)))
    return _eval(fn.body, env)


def _eval(node, env):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "id":
        if node[1] in env:
            return env[node[1]]
        raise HandlerError(f"handler 引用了未定义的变量 {node[1]!r}")
    if kind == "arr":
        return [_eval(x, env) for x in node[1]]
    if kind == "obj":
        return {k: _eval(v, env) for k, v in node[1]}
    if kind == "func":
        return _Func(node[1], node[2])
    if kind == "member":
        return _get_member(_eval(node[1], env), node[2])
    if kind == "index":
        obj = _eval(node[1], env)
        idx = _eval(node[2], env)
        try:
            if isinstance(obj, dict):
                return obj.get(str(idx))
            return obj[int(idx)]
        except (IndexError, TypeError, ValueError):
            return None
    if kind == "call":
        callee = node[1]
        args = [_eval(a, env) for a in node[2]]
        if callee[0] == "member":
            obj = _eval(callee[1], env)
            return _call_method(obj, callee[2], args)
        return _invoke(_eval(callee, env), args)
    if kind == "un":
        value = _eval(node[2], env)
        return (not _truthy(value)) if node[1] == "!" else -value
    if kind == "bin":
        op = node[1]
        left = _eval(node[2], env)
        if op == "&&":
            return _eval(node[3], env) if _truthy(left) else left
        if op == "||":
            return left if _truthy(left) else _eval(node[3], env)
        right = _eval(node[3], env)
        if op in ("==", "==="):
            return left == right
        if op in ("!=", "!=="):
            return left != right
        if op == "+":
            return left + right
        if op == "-":
            return left - right
        if op == "*":
            return left * right
        if op == "/":
            return left / right
        if op == "%":
            return left % right
        if op == "<":
            return left < right
        if op == ">":
            return left > right
        if op == "<=":
            return left <= right
        if op == ">=":
            return left >= right
    if kind == "cond":
        return _eval(node[2], env) if _truthy(_eval(node[1], env)) else _eval(node[3], env)
    raise HandlerError(f"handler 里不支持的表达式：{kind}")


def _split_handler(src: str) -> tuple[list[str], str]:
    """把 handler 拆成 (参数名, 表达式)。支持 `res => e`、`function(res){return e}`。"""
    text = src.strip().rstrip(";").strip()
    m = re.match(r"^(?:async\s+)?function\s*\(([^)]*)\)\s*\{([\s\S]*)\}$", text)
    if m:
        params = [p.strip() for p in m.group(1).split(",") if p.strip()]
        body = m.group(2)
        rm = re.search(r"return\s+([\s\S]*?);?\s*$", body)
        if not rm:
            raise HandlerError("handler 的 function 体里没有 return 表达式")
        return params, rm.group(1).strip()
    m = re.match(r"^\(?\s*([A-Za-z_$][\w$]*)\s*\)?\s*=>\s*([\s\S]+)$", text)
    if m:
        return [m.group(1)], m.group(2).strip()
    return ["res"], text


def eval_handler(src: str, res) -> object:
    """对响应 JSON 求 handler 的值。"""
    params, expression = _split_handler(src)
    node = _Parser(_tokenize(expression)).parse()
    env = {params[0] if params else "res": res}
    return _eval(node, env)


def handler_to_answer(value) -> str:
    """handler 的返回值 → 答案文本。列表取非空项，字典取 answer 字段。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        parts = [handler_to_answer(x) for x in value]
        return "\n".join(p for p in parts if p)
    if isinstance(value, dict):
        for key in ("answer", "answers", "result", "data"):
            if key in value:
                got = handler_to_answer(value[key])
                if got:
                    return got
        return ""
    return ""


DEFAULT_HANDLER_PATHS = (
    "res.data.answer", "res.answer", "res.data[0].answer",
    "res.data", "res.question.answer", "res.result.answer",
)


# ---------------------------------------------------------------- 配置与请求

def _substitute(value, question: Question):
    """递归替换 data 里的 ${title}/${options}/${type}/${images} 占位符。"""
    if isinstance(value, str):
        return (value.replace("${title}", question.stem_text)
                .replace("${options}", question.options_text)
                .replace("${type}", question.type_name or question.answer_type)
                .replace("${images}", ""))
    if isinstance(value, list):
        return [_substitute(v, question) for v in value]
    if isinstance(value, dict):
        return {k: _substitute(v, question) for k, v in value.items()}
    return value


@dataclass
class AnswererEntry:
    name: str
    url: str
    method: str = "POST"
    headers: dict = field(default_factory=dict)
    data: dict = field(default_factory=dict)
    handler: str = ""

    def payload(self, question: Question) -> dict:
        return _substitute(self.data or {}, question)


@dataclass
class Answerer:
    """一组题库接口 + 本地缓存。query 返回 (答案, 来源名) 或 None。"""

    entries: list[AnswererEntry]
    cache_path: Path = CACHE_PATH
    use_cache: bool = False
    timeout: float = DEFAULT_TIMEOUT
    _cache: dict = field(default_factory=dict)

    def __post_init__(self):
        if not self.use_cache:
            return
        # 读取时就按 TTL 过滤：过期条目当没有，不让旧答案继续命中
        self._cache = {key: hit for key, hit in self._load_cache_file().items()
                       if self._usable(hit) is not None}

    def _load_cache_file(self) -> dict:
        """读缓存文件；读坏了先备份成 .corrupt 再重建，不静默丢用户数据。"""
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (ValueError, OSError) as exc:
            backup = self.cache_path.with_name(self.cache_path.name + ".corrupt")
            try:
                os.replace(self.cache_path, backup)
            except OSError:
                pass
            LOG.warn(f"题库缓存读不出来，已备份为 {backup.name} 并重建：{exc}")
            return {}
        if not isinstance(data, dict):
            LOG.warn("题库缓存顶层不是对象，忽略并重建")
            return {}
        return data

    @staticmethod
    def _usable(hit) -> str | None:
        """缓存条目可用性：有答案且未过 _CACHE_TTL；老条目没 updatedAt 一律当过期。"""
        if not isinstance(hit, dict) or not isinstance(hit.get("answer"), str):
            return None
        if not hit["answer"]:
            return None
        stamp = hit.get("updatedAt")
        if not isinstance(stamp, (int, float)) or isinstance(stamp, bool):
            return None
        if time.time() - stamp > _CACHE_TTL:
            return None
        return hit["answer"]

    def _remember(self, key: str, entry: dict) -> None:
        """远端命中：先并回磁盘上的最新内容再写，避免全量重写冲掉别的进程刚写入的条目。"""
        merged = {cached_key: hit for cached_key, hit in self._load_cache_file().items()
                  if self._usable(hit) is not None}
        merged.update(self._cache)
        merged[key] = entry
        self._cache = merged
        self._save_cache()

    @staticmethod
    def cache_key(question: Question) -> str:
        def normalize(text):
            return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(text))).strip()

        def identity(q):
            return {"type": str(q.answer_type), "stem": normalize(q.stem_text),
                    "options": [[normalize(letter), normalize(text)]
                                for letter, text in q.options],
                    "children": [{"id": child.qid, **identity(child)}
                                 for child in getattr(q, "children", [])]}

        raw = json.dumps(identity(question), ensure_ascii=False,
                         separators=(",", ":"), sort_keys=True)
        return "v2:sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _save_cache(self) -> None:
        if not self.use_cache:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        temp_name = None
        try:
            with tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.cache_path.parent,
                    prefix=self.cache_path.name + ".", suffix=".tmp", delete=False) as out:
                temp_name = out.name
                json.dump(self._cache, out, ensure_ascii=False, indent=1)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp_name, self.cache_path)
        finally:
            if temp_name and os.path.exists(temp_name):
                os.unlink(temp_name)

    def query(self, question: Question) -> tuple[str, str] | None:
        key = self.cache_key(question)
        if self.use_cache:
            cached = self._usable(self._cache.get(key))
            if cached:
                return cached, f"缓存({self._cache[key].get('source', '?')})"
        for entry in self.entries:
            try:
                answer = self._ask(entry, question)
            except (requests.RequestException, ValueError, KeyError) as exc:
                LOG.warn(f"题库「{entry.name}」查询失败：{exc}")
                continue
            if answer:
                if self.use_cache:
                    self._remember(key, {"answer": answer, "source": entry.name,
                                         "updatedAt": time.time()})
                return answer, entry.name
        return None

    def _ask(self, entry: AnswererEntry, question: Question) -> str:
        url = _substitute(entry.url, question)
        headers = {"User-Agent": DEFAULT_UA, **entry.headers}
        data = entry.payload(question)
        method = (entry.method or "POST").upper()
        LOG.debug(f"题库请求 {method} {url} data={json.dumps(data, ensure_ascii=False)[:200]}")
        if method == "GET":
            resp = requests.get(url, params=data, headers=headers, timeout=self.timeout)
        elif "json" in str(headers.get("Content-Type", "")).lower():
            resp = requests.post(url, json=data, headers=headers, timeout=self.timeout)
        else:
            resp = requests.post(url, data=data, headers=headers, timeout=self.timeout)
        resp.raise_for_status()
        body = resp.json()
        if entry.handler:
            return handler_to_answer(eval_handler(entry.handler, body))
        for path in DEFAULT_HANDLER_PATHS:
            got = handler_to_answer(eval_handler(f"res => {path}", body))
            if got:
                LOG.debug(f"题库「{entry.name}」未配 handler，自动取 {path}")
                return got
        return ""


def load_answerers(path: str, use_cache: bool = False) -> Answerer:
    """读 OCS AnswererWrapper 配置（数组）。也接受单个对象。"""
    raw = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise ValueError("题库配置必须是 [{name,url,method,headers,data,handler}] 数组")
    entries = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or not item.get("url"):
            raise ValueError(f"题库配置第 {i + 1} 项缺 url")
        entries.append(AnswererEntry(
            name=item.get("name") or f"answerer{i + 1}",
            url=item["url"],
            method=item.get("method") or "POST",
            headers=item.get("headers") or {},
            data=item.get("data") or {},
            handler=item.get("handler") or "",
        ))
    return Answerer(entries=entries, use_cache=use_cache)


# ---------------------------------------------------------------- answer 子命令

def cmd_answer(args) -> int:
    """对一份作业的每道题查题库，只打印，不提交。"""
    from .nav import resolve_work, session_for
    from .pages import parse_dowork
    from .render import emit_json

    sess = session_for(args)
    _, item = resolve_work(
        sess, getattr(args, "course", "") or "",
        course_id=getattr(args, "course_id", ""),
        class_id=getattr(args, "class_id", ""),
        work_id=getattr(args, "work_id", ""),
        title=getattr(args, "title", ""),
        index=getattr(args, "index", None))
    url, html = sess.open_work(item["url"])
    page = parse_dowork(html, url)
    answerer = load_answerers(args.answerer, use_cache=args.cache)
    rows = []
    for question in page.questions:
        hit = answerer.query(question)
        rows.append({
            "qid": question.qid,
            "number": question.number,
            "type": question.answer_type,
            "typeName": question.type_name,
            "stem": question.stem_text,
            "options": [{"letter": letter, "text": text}
                        for letter, text in question.options],
            "answer": hit[0] if hit else "",
            "source": hit[1] if hit else "",
            "found": bool(hit),
        })
    if args.json:
        emit_json(rows)
        return 0
    for row in rows:
        mark = "✓" if row["found"] else "✗"
        print(f"{mark} [{row['number']}] qid={row['qid']} "
              f"({row['typeName'] or row['type']}) {row['stem'][:70]}")
        for opt in row["options"]:
            print(f"      {opt['letter'] or '·'}. {opt['text'][:60]}")
        if row["found"]:
            print(f"      → {row['answer'].replace(chr(10), ' / ')[:160]}"
                  f"   [{row['source']}]")
        else:
            print("      → 题库没查到")
    found = sum(1 for r in rows if r["found"])
    print(f"\n{found}/{len(rows)} 道题在题库里查到答案")
    return 0

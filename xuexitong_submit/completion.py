"""仅使用 argparse 与本地白名单缓存的补全，不导入客户端。"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
import tempfile


DEFAULT_CACHE_PATH = Path.home() / ".xxsubmit" / "completion_cache.json"
_COMPLETION_TTL = 86400  # 24h：补全里的课名/作业名过期就重新探测，不拿陈旧缓存
_COURSE_FIELDS = ("name", "course_name", "coursename", "courseName")
_TITLE_FIELDS = ("title", "work_title", "workTitle", "name")


def _read_cache(cache_path=None) -> dict:
    try:
        path = Path(cache_path) if cache_path is not None else DEFAULT_CACHE_PATH
        if path.stat().st_size > 2_000_000:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        # 没有时间戳或超过 TTL 一律当空：让调用方重新探测，别拿陈旧名字补全
        updated = data.get("updatedAt")
        if not isinstance(updated, (int, float)) or isinstance(updated, bool):
            return {}
        return data if time.time() - updated <= _COMPLETION_TTL else {}
    except (OSError, ValueError):
        return {}


def _names(items, fields) -> list[str]:
    result = []
    for item in items or []:
        value = item if isinstance(item, str) else next(
            (item[key] for key in fields if isinstance(item, dict) and isinstance(item.get(key), str)),
            None,
        )
        if value and "\n" not in value and "\r" not in value and "\x00" not in value:
            result.append(value)
    return sorted(set(result), key=str.casefold)


def update_cache(courses=None, homework=None, cache_path=None) -> None:
    """保存课程名/作业标题，不保存会话、URL、签名或完整响应。"""
    path = Path(cache_path) if cache_path is not None else DEFAULT_CACHE_PATH
    data = _read_cache(path)
    # Rebuild only approved fields, including on updates to existing caches.
    clean = {key: _names(data.get(key, []), ()) for key in ("courses", "homework")}
    if courses is not None:
        clean["courses"] = _names(courses, _COURSE_FIELDS)
    if homework is not None:
        clean["homework"] = _names(homework, _TITLE_FIELDS)
    clean["updatedAt"] = time.time()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".completion-", suffix=".tmp", delete=False) as stream:
            temporary = stream.name
            json.dump(clean, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


def _unquote(value: str) -> str:
    if value[:1] in ("'", '"'):
        quote = value[0]
        value = value[1:]
        if value.endswith(quote):
            value = value[:-1]
        if quote == "'":
            value = value.replace("''", "'")
    return value


def _values(action, cache) -> list[str]:
    # Never offer guesses for credentials or arbitrary file paths.
    dest = action.dest.replace("-", "_").lower()
    if any(part in dest for part in ("password", "secret", "cookie", "token", "credential", "key")):
        return []
    if action.choices is not None and not isinstance(action, argparse._SubParsersAction):
        return [str(item) for item in action.choices]
    if dest in ("course", "course_name", "coursename"):
        return _names(cache.get("courses", []), _COURSE_FIELDS)
    if dest in ("title", "work_title", "homework_title"):
        return _names(cache.get("homework", []), _TITLE_FIELDS)
    return []


def complete(parser: argparse.ArgumentParser, words, cache_path=None) -> list[str]:
    """words 包含可执行文件和当前词；词间空格后需附加末尾空字符串。"""
    if not isinstance(words, (list, tuple)) or not words or not all(isinstance(w, str) for w in words):
        return []
    tokens = list(words[1:])
    partial = _unquote(tokens.pop()) if tokens else ""
    active = parser
    ancestors = [parser]
    positional_index = 0
    pending = None
    remaining = 0
    options_ended = False
    variadic_tokens = []

    def options():
        return {flag: action for p in ancestors for action in p._actions for flag in action.option_strings}

    def positionals():
        return [a for a in active._actions if not a.option_strings]

    for raw in tokens:
        token = _unquote(raw)
        if pending is not None:
            if remaining not in ("*", "+", "?") or not token.startswith("-"):
                if isinstance(remaining, int):
                    remaining -= 1
                    if remaining == 0:
                        pending = None
                elif remaining == "?":
                    pending = None
                continue
            pending = None
        if token == "--":
            options_ended = True
            continue
        if token.startswith("-") and not options_ended:
            flag, equal, _ = token.partition("=")
            action = options().get(flag)
            if action is not None and action.nargs != 0 and not equal:
                pending = action
                remaining = action.nargs if action.nargs is not None else 1
            continue
        positional = positionals()
        if positional_index >= len(positional):
            continue
        action = positional[positional_index]
        if isinstance(action, argparse._SubParsersAction):
            child = action.choices.get(token)
            if child is None:
                return []
            active = child
            ancestors.append(child)
            positional_index = 0
        elif action.nargs not in ("*", "+"):
            positional_index += 1
        else:
            variadic_tokens.append(token)
    cache = _read_cache(cache_path)
    candidates = []
    prefix = partial
    if pending is not None and (not partial.startswith("-") or not isinstance(remaining, str)):
        candidates = _values(pending, cache)
    elif partial.startswith("-") and not options_ended:
        flag, equal, value = partial.partition("=")
        if equal:
            action = options().get(flag)
            return [flag + "=" + item for item in _values(action, cache)
                    if item.casefold().startswith(_unquote(value).casefold())] if action else []
        candidates = [flag for flag, action in options().items()
                      if action.help != argparse.SUPPRESS]
    else:
        positional = positionals()
        if positional_index < len(positional):
            action = positional[positional_index]
            if isinstance(action, argparse._SubParsersAction):
                candidates = [name for name in action.choices if not name.startswith("__")]
            elif (active.prog.split()[-1:] == ["hw"]
                  and action.dest == "parts" and positional_index == 0):
                # ``hw`` keeps a variadic positional for legacy ``hw COURSE``.
                # Still expose its modern verbs when the user starts a new word.
                candidates = (_names(cache.get("courses", []), _COURSE_FIELDS)
                              if not variadic_tokens or
                              (len(variadic_tokens) == 1 and variadic_tokens[0] in
                               {"list", "show", "export", "submit"}) else [])
                if not variadic_tokens:
                    candidates += ["list", "show", "export", "submit"]
            else:
                candidates = _values(action, cache)
        if not partial and not options_ended:
            candidates += [flag for flag, action in options().items() if action.help != argparse.SUPPRESS]
    return sorted({item for item in candidates if item.casefold().startswith(prefix.casefold())},
                  key=str.casefold)


def powershell_script(executable: str = "xxsubmit") -> str:
    """生成原生 completer；用户参数只通过 JSON stdin 传递。"""
    command = "'" + executable.replace("'", "''") + "'"
    return r"""# xxsubmit PowerShell completion (offline)
Register-ArgumentCompleter -Native -CommandName __COMMAND__ -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)
    $words = [System.Collections.Generic.List[string]]::new()
    $words.Add(__COMMAND__)
    $elements = @($commandAst.CommandElements)
    for ($i = 1; $i -lt $elements.Count; $i++) {
        $element = $elements[$i]
        if ($element.Extent.StartOffset -ge $cursorPosition) { break }
        if ($wordToComplete -and $element.Extent.EndOffset -ge $cursorPosition) { break }
        if ($element -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
            $words.Add($element.Value)
        } else {
            $words.Add($element.Extent.Text)
        }
    }
    $words.Add($wordToComplete)
    $json = ConvertTo-Json -InputObject @($words.ToArray()) -Compress
    $xxsubmitCommand = __COMMAND__
    $savedOutputEncoding = $OutputEncoding
    try {
        $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
        $result = $json | & $xxsubmitCommand '__complete' '--stdin' 2>$null
        if ($LASTEXITCODE -ne 0) { return }
        foreach ($candidate in ($result | ConvertFrom-Json)) {
            $text = [string]$candidate
            $insert = $text
            if ($text -match '[^\p{L}\p{N}_./:\\=-]') {
                $insert = "'" + $text.Replace("'", "''") + "'"
            }
            [System.Management.Automation.CompletionResult]::new(
                $insert, $text, 'ParameterValue', $text)
        }
    } catch { return }
    finally { $OutputEncoding = $savedOutputEncoding }
}
""".replace("__COMMAND__", command)

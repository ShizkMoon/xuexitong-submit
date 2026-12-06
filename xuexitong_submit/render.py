# -*- coding: utf-8 -*-
"""终端输出：表格、键值块、JSON。

数据一律走 stdout，进度/警告走 stderr（见 models.Logger），这样
`xxsubmit materials X > list.txt` 不会被日志污染。
"""

from __future__ import annotations

import json


def width(text: str) -> int:
    """显示宽度（全角 2 / 半角 1），中文表格对齐用。"""
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in str(text))


def pad(text: str, w: int) -> str:
    text = str(text)
    return text + " " * max(0, w - width(text))


def table(headers, rows) -> str:
    widths = [max([width(h)] + [width(r[i]) for r in rows]) for i, h in enumerate(headers)]
    out = ["  ".join(pad(h, widths[i]) for i, h in enumerate(headers)).rstrip()]
    out.append("  ".join("-" * w for w in widths))
    for r in rows:
        out.append("  ".join(pad(c, widths[i]) for i, c in enumerate(r)).rstrip())
    return "\n".join(out)


def emit_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def kv(rows) -> str:
    w = max(width(k) for k, _ in rows) if rows else 0
    return "\n".join(f"  {pad(k, w)}  {v}" for k, v in rows)


def bar(done: int, total: int, cells: int = 20) -> str:
    """进度条：`██████░░░░░░░░  33%`。total=0 时返回空串。"""
    if not total:
        return ""
    ratio = max(0.0, min(1.0, done / total))
    filled = round(ratio * cells)
    return "█" * filled + "░" * (cells - filled) + f" {ratio * 100:5.1f}%"

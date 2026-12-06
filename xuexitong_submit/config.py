# -*- coding: utf-8 -*-
"""用户配置：~/.xxsubmit/config.json

存常用参数：默认 answerer 路径、默认课程过滤、超时、缓存开关。
命令行参数优先于配置文件。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("XXSUBMIT_CONFIG_DIR",
                                 Path.home() / ".xxsubmit"))
CONFIG_PATH = CONFIG_DIR / "config.json"


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return data
    except (ValueError, OSError):
        return {}


def get(key: str, default=None):
    return load_config().get(key, default)


def apply_defaults(args, defaults: dict) -> None:
    for key, value in defaults.items():
        attr = key.replace("-", "_")
        if not hasattr(args, attr) or getattr(args, attr) in (None, "", [], False):
            setattr(args, attr, value)

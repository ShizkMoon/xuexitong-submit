# -*- coding: utf-8 -*-
"""解释器环境兜底：让没开 system-site-packages 的 venv 也能看到基础解释器的包。

开发机上的 `python` 可能是工具链自带的 venv，它看不到基础解释器里装好的
xuexitong-cli / requests / pycryptodome。把基础解释器的 site-packages 追加
进 sys.path（只读复用，不写回、不改装）。

由包 __init__ 在导入时调用一次，所以任何子模块 import requests 都不会踩空。
"""

from __future__ import annotations

import sys
import sysconfig


def ensure_base_site_packages() -> None:
    purelib = sysconfig.get_paths(
        vars={"base": sys.base_prefix, "platbase": sys.base_prefix})["purelib"]
    if purelib and purelib != sysconfig.get_paths()["purelib"] and purelib not in sys.path:
        sys.path.append(purelib)

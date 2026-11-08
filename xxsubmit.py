#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""开发态入口：不装包也能 `python xxsubmit.py ...`（等价于 xxsubmit 命令）。"""

import sys

from xuexitong_submit.cli import main

if __name__ == "__main__":
    sys.exit(main())

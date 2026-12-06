# -*- coding: utf-8 -*-
"""xuexitong-submit —— 学习通（超星）CLI。

协议层（登录、课程、作业列表、课表、资料、通知）复用 xuexitong-cli 的
xuexitong_mcp.client，本包补它没有的那几段：作业作答页解析、附件上传、
多题型答案构造与提交、题库（OCS AnswererWrapper 协议）、签到。
"""

from .env import ensure_base_site_packages

ensure_base_site_packages()

__version__ = "0.2.0"
__all__ = ["__version__"]

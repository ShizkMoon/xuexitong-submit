# -*- coding: utf-8 -*-
"""作业状态：把页面上的中文状态措辞收敛成唯一枚举。

列表页、详情页、批量 probe、暂存恢复各有各的 status 文案（「未交」/「未提交」/
「待批阅」…），四套字符串比较迟早对不上。全包只保留 parse_status 一个映射入口，
新增措辞只改这里。
"""

from __future__ import annotations

import re
from enum import Enum


class WorkStatus(str, Enum):
    """作业状态。str 子类，直接进 JSON 就是 "pending"/"submitted"…"""

    PENDING = "pending"      # 未交：可作答、可提交
    SUBMITTED = "submitted"  # 已交/待批阅：写完了，等批改
    GRADED = "graded"        # 已批改/已评分：有分数，只读
    UNKNOWN = "unknown"      # 没见过的措辞：按最保守处理，不许提交

    @property
    def is_open(self) -> bool:
        """可作答/可提交——只有「未交」算还开着的作业。"""
        return self is WorkStatus.PENDING

    @property
    def is_submitted(self) -> bool:
        """写请求已落到服务器（已交或已批改）；提交后回读只认这一侧。"""
        return self in (WorkStatus.SUBMITTED, WorkStatus.GRADED)


# 判断次序有意义：先认「未交」，否则「未提交」会被「已提交」这类子串交叉命中。
_PENDING_MARKERS = ("未交", "未提交", "未完成", "未作答", "待完成", "待做")
_GRADED_MARKERS = ("已完成", "已批阅", "已批改", "已评阅", "已评分")
_SUBMITTED_MARKERS = ("已交", "已提交", "待批阅", "待批改")


def parse_status(status) -> WorkStatus:
    """页面状态文字（或已经是枚举）→ WorkStatus；空串/未知措辞一律 UNKNOWN。"""
    if isinstance(status, WorkStatus):
        return status
    text = re.sub(r"\s+", "", str(status or ""))
    if not text:
        return WorkStatus.UNKNOWN
    if any(marker in text for marker in _PENDING_MARKERS):
        return WorkStatus.PENDING
    if any(marker in text for marker in _GRADED_MARKERS):
        return WorkStatus.GRADED
    if any(marker in text for marker in _SUBMITTED_MARKERS):
        return WorkStatus.SUBMITTED
    return WorkStatus.UNKNOWN

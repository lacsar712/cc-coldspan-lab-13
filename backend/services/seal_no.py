# -*- coding: utf-8 -*-
"""连续封号：解析、指纹、空档计算。

只放纯函数，不碰数据库，供 seal_svc（取号写口）与 survey_svc（连续对账）共用，
避免两边各自解释“连续”而出现第二套口径。
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Iterable

_SEAL_RE = re.compile(r"^SEAL-(\d+)$")


def parse(seal_no: str | None) -> int | None:
    """解析 SEAL-<整数>；不合格式返回 None。"""
    m = _SEAL_RE.match(str(seal_no or "").strip())
    return int(m.group(1)) if m else None


def format_no(number: int) -> str:
    return f"SEAL-{int(number)}"


def fingerprint(seal_no: str, box_code: str, route_seg: str) -> str:
    """旁路轨指纹：封号 + 箱号 + 路段，用于影子对账。"""
    raw = f"{seal_no}|{box_code}|{route_seg}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _gap(nums: list[int]) -> dict[str, Any]:
    return {
        "from": format_no(nums[0]),
        "to": format_no(nums[-1]),
        "missing": [format_no(n) for n in nums],
        "count": len(nums),
    }


def gap_ranges(observed: Iterable[int]) -> list[dict[str, Any]]:
    """在 observed 的最小~最大区间内，把缺失号按连续段分组。"""
    nums = sorted({int(n) for n in observed})
    if not nums:
        return []
    gaps: list[dict[str, Any]] = []
    run: list[int] = []
    for n in range(nums[0], nums[-1] + 1):
        if n in set(nums):
            if run:
                gaps.append(_gap(run))
                run = []
        else:
            run.append(n)
    if run:
        gaps.append(_gap(run))
    return gaps

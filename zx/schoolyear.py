"""学年窗口计算（中国中小学：8 月 1 日切学年）。

接口 ``startSchoolYear`` / ``endSchoolYear`` 收的是毫秒时间戳，不是「学年编号」。
之前 ``report.list_reports`` 把窗口写成了 ``now.year - index - 1`` 起算，
导致「当前学年」永远被跳过——2026 年 9 月之后的数据全部查不到。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Tuple

CST = timezone(timedelta(hours=8))
SCHOOL_YEAR_START_MONTH = 8
SCHOOL_YEAR_START_DAY = 1


def start_of_year(year: int) -> datetime:
    """某个学年的起点（该年 8 月 1 日 00:00 +08:00）。"""
    return datetime(year, SCHOOL_YEAR_START_MONTH, SCHOOL_YEAR_START_DAY, tzinfo=CST)


def current_year_start(now: datetime | None = None) -> int:
    """当前所在学年的起始年份（2026-09 ~ 2027-07 都返回 2026）。"""
    now = now or datetime.now(CST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=CST)
    return now.year if now >= start_of_year(now.year) else now.year - 1


def bounds(year: int) -> Tuple[int, int]:
    """学年 ``year`` 的 [start, end) 毫秒区间（end 为下一学年起点）。"""
    start = int(start_of_year(year).timestamp() * 1000)
    end = int(start_of_year(year + 1).timestamp() * 1000)
    return start, end


def recent_bounds(count: int = 3, now: datetime | None = None) -> list[Tuple[int, int]]:
    """最近 ``count`` 个学年的毫秒区间，新的在前（含当前学年）。"""
    base = current_year_start(now)
    return [bounds(base - index) for index in range(max(1, count))]


def year_code(now: datetime | None = None) -> str:
    """当前学年代码，形如 ``2026-2027``。"""
    base = current_year_start(now)
    return f"{base}-{base + 1}"

"""学年窗口探针：打印接口真实返回的学年列表、窗口、各窗口考试条数。

用法（在便携包目录里）：
    set PYTHONPATH=%CD%\vendor
    py -3 years_probe.py
或直接把本文件放到便携包根目录，双击 `诊断学年.bat`。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# 允许把本文件放在 probe/ 或便携包根目录下运行
_HERE = Path(__file__).resolve().parent
for _cand in (_HERE, _HERE.parent):
    if str(_cand) not in sys.path:
        sys.path.insert(0, str(_cand))

from zx import schoolyear
from zx.api import ZhixueClient
from zx.config import Config
from zx.report import ReportClient


def fmt_ms(ms: int) -> str:
    from datetime import datetime

    if not ms:
        return "-"
    return datetime.fromtimestamp(ms / 1000, schoolyear.CST).strftime("%Y-%m-%d")


def main() -> int:
    cfg = Config.load()
    print(f"配置文件 {cfg.path}")
    print(f"当前学年代码 {schoolyear.year_code()}（8 月 1 日切学年）")
    print(f"本机时间 {schoolyear.year_code()} / window {[fmt_ms(x) for x in schoolyear.bounds(schoolyear.current_year_start())]}")
    if not cfg.token:
        print("没有 token：先在 GUI 点「刷新登录态」，或 login 一次")
        return 1

    client = ZhixueClient(
        cfg.token,
        cfg.uid,
        timeout=30,
        session_id=str(cfg.get("tlsysSessionId") or ""),
    )
    try:
        raw = client._www_get("/zhixuebao/base/common/academicYear") or []
    except Exception as exc:  # noqa: BLE001
        print(f"\n[!] 取学年列表失败：{exc}")
        print("    token 很可能已过期：先在 GUI 点「刷新登录态」，再重跑本脚本。")
        return 2
    print("\n=== 接口原始返回（/zhixuebao/base/common/academicYear）===")
    print(json.dumps(raw, ensure_ascii=False)[:1200])

    years = client.academic_years()
    print("\n=== 客户端解析后的学年（倒序）===")
    print(f"{'code':<12}{'begin':<12}{'end':<12}{'考试数':>6}")
    total_latest = None
    for index, year in enumerate(years[:6]):
        try:
            count = sum(1 for _ in client.iter_exams(year))
        except Exception as exc:  # noqa: BLE001
            count = f"ERR({exc})"
        print(f"{year.code:<12}{fmt_ms(year.begin_ms):<12}{fmt_ms(year.end_ms):<12}{count:>6}")
        if index == 0:
            total_latest = count

    print("\n=== 报告列表（近 1/2/3 学年）===")
    report = ReportClient(cfg.token)
    for span in (1, 2, 3):
        rows = report.list_reports("exam", years=span)
        newest = max((int(x.get("examCreateDateTime") or 0) for x in rows), default=0)
        print(f"  近{span}学年：{len(rows)} 份，最新 {fmt_ms(newest)}")

    print("\n=== 按「当前学年窗口」直接查考试 ===")
    start, end = schoolyear.bounds(schoolyear.current_year_start())
    print(f"窗口 {fmt_ms(start)} ~ {fmt_ms(end)}")
    print(f"本学年考试数 {total_latest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

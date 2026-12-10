"""统计试卷库规模：每个（学科×省）第一页返回的 pageAll 汇总，用于评估全量抓取成本。

用法::

    python probe/lib_count.py 数学 物理 化学 语文 英语 生物
"""

from __future__ import annotations

import sys

sys.path.insert(0, ".")

from zx.config import Config  # noqa: E402
from zx.secretpaper import SecretPaperClient  # noqa: E402
from zx.throttle import Throttle  # noqa: E402


def main(argv) -> int:
    cfg = Config.load()
    client = SecretPaperClient(
        str(cfg.get("axToken") or ""),
        str(cfg.get("axUi") or ""),
        throttle=Throttle(min_delay=0.2, max_delay=0.5),
    )
    subjects = argv or ["数学"]
    conds = client.conditions()
    provinces = conds.get("provinces") or []
    grades = {(g.get("name") or g.get("label")): g.get("code") for g in conds.get("grades") or []}
    grade_code = grades.get("高三", "12")

    total_all = 0
    for subject in subjects:
        subj_total = 0
        rows = []
        for province in provinces:
            pid = str(province.get("areaId") or province.get("id") or "")
            total, _items = client.papers(
                province_id=pid,
                grade_code=grade_code,
                subject_code=_subject_code(client, subject),
                page=1,
                page_size=1,
            )
            if total:
                rows.append((str(province.get("areaName") or province.get("label")), total))
                subj_total += total
        total_all += subj_total
        print(f"{subject}: 共 {subj_total} 份，覆盖 {len(rows)} 个省")
        for label, count in sorted(rows, key=lambda r: -r[1])[:5]:
            print(f"    {label}: {count}")
    print(f"\n六科合计（高三、全部年份/地区）：{total_all} 份")
    return 0


def _subject_code(client, name: str) -> str:
    for item in client.subjects():
        if str(item.get("label")) == name or str(item.get("name")) == name:
            return str(item.get("code") or "")
    return ""


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

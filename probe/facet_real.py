"""用真实账号数据验证试卷库筛选维度（等价于 GUI 的加载 → 统计）。"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zx.api import ZhixueClient, ZhixueError  # noqa: E402
from zx.config import Config  # noqa: E402
from zx.gui import (  # noqa: E402
    exam_type_label,
    exam_year_label,
    region_label,
)
from zx.export import subject_of  # noqa: E402


def main() -> int:
    cfg = Config.load()
    client = ZhixueClient(
        cfg.token, cfg.uid, session_id=str(cfg.get("tlsysSessionId") or "")
    )
    years = client.academic_years()
    exams = client.exams(years)
    print(f"考试：{len(exams)} 场（学年 {len(years)} 个）")

    papers = []
    for index, exam in enumerate(exams, 1):
        try:
            for paper in client.papers(str(exam.get("examId") or "")):
                papers.append((exam, paper))
        except ZhixueError as exc:
            print(f"  ! {exam.get('examName')}: {exc.message}")
        if index % 20 == 0:
            print(f"  … {index}/{len(exams)}")
    print(f"试卷：{len(papers)} 份")

    try:
        profile = client.account_profile()
    except ZhixueError as exc:
        profile = {}
        print(f"画像获取失败：{exc.message}")
    print(
        "画像：",
        profile.get("schoolName"),
        profile.get("gradeName"),
        region_label(str(profile.get("schoolCode") or "")),
    )

    for name, fn in (
        ("年份", lambda e, p: exam_year_label(e)),
        ("年级", lambda e, p: profile.get("gradeName") or "未知年级"),
        ("地区", lambda e, p: region_label(str(profile.get("schoolCode") or ""))),
        ("学校", lambda e, p: profile.get("schoolName") or "未知学校"),
        ("学科", lambda e, p: subject_of(p)),
        ("类型", lambda e, p: exam_type_label(e)),
    ):
        counter = Counter(fn(e, p) for e, p in papers)
        top = "，".join(f"{k}×{v}" for k, v in counter.most_common(6))
        print(f"{name}：{len(counter)} 种 → {top}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

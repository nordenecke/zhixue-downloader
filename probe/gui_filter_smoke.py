"""GUI 冒烟：合成数据 + 画像，验证试卷库多维筛选并截图。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import ImageGrab  # noqa: E402

import zx.gui as g  # noqa: E402
from zx.config import Config  # noqa: E402


def main() -> int:
    app = g.App(Config.load())
    app.update()
    app.profile = {
        "schoolName": "南京市第九中学",
        "gradeName": "高三年级",
        "clazzLabel": "长江路校区",
        "schoolCode": "320102027",
        "phaseName": "高中",
    }
    app.exams = [
        {
            "examId": "a" * 32,
            "examName": "2027届高三年级期中模拟检测",
            "examCreateDateTime": 1796054400000,
            "examType": "monthlyExam",
            "score": 0,
            "standardTotalScore": 0,
        },
        {
            "examId": "b" * 32,
            "examName": "12.1高三英语第十四周英语周测",
            "examCreateDateTime": 1796124594000,
            "examType": "weeklyExam",
            "score": 97,
            "standardTotalScore": 110,
        },
    ]
    app.fill_exams()

    rows = []
    for subject, code in [("语文", "01"), ("数学", "02"), ("英语", "03"), ("物理", "04"), ("化学", "05")]:
        rows.append(
            (
                app.exams[0],
                {
                    "paperId": "p" + code,
                    "paperName": f"期中模拟检测({subject})",
                    "subjectCode": code,
                    "userScore": 100 + int(code),
                    "standardScore": 150,
                },
            )
        )
    rows.append(
        (
            app.exams[1],
            {
                "paperId": "p99",
                "paperName": "第十四周英语周测(英语)",
                "subjectCode": "03",
                "userScore": 97,
                "standardScore": 110,
            },
        )
    )
    app.paper_rows = rows
    app.fill_papers()
    app.notebook.select(1)

    print("facets:", app.paper_facets())
    checks = [
        (app.paper_subject, "物理"),
        (app.paper_type, "周测"),
        (app.paper_grade, "高三年级"),
        (app.paper_region, "江苏"),
        (app.paper_school, "南京市第九中学"),
    ]
    for var, value in checks:
        for other, _v in checks:
            other.set(g.ALL_VALUE if other is not app.paper_subject else g.ALL_SUBJECTS)
        app.paper_subject.set(g.ALL_SUBJECTS)
        var.set(value)
        app.apply_paper_filter()
        print(f"  {value} -> {app.paper_count['text']}")

    for var, _v in checks:
        var.set(g.ALL_VALUE)
    app.paper_subject.set(g.ALL_SUBJECTS)
    app.apply_paper_filter()
    app.update()
    time.sleep(0.4)
    app.update()
    ImageGrab.grab(all_screens=True).save("out/screen_filters.png")
    print("saved out/screen_filters.png")
    app._stop = True
    app.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())

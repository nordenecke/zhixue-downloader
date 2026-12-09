"""打印关键接口返回的字段结构（键名+值预览），用于确定导出 schema。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zx.api import ZhixueClient  # noqa: E402
from zx.config import Config  # noqa: E402


def shape(obj, depth=0, max_depth=4, key=""):
    pad = "  " * depth
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                print(f"{pad}{k}: {type(v).__name__}({len(v)})")
                if depth < max_depth:
                    shape(v, depth + 1, max_depth)
            else:
                s = str(v).replace("\n", " ")
                print(f"{pad}{k}: {s[:110]}")
    elif isinstance(obj, list):
        if not obj:
            print(f"{pad}<empty>")
            return
        print(f"{pad}[0] of {len(obj)}:")
        if depth < max_depth and isinstance(obj[0], (dict, list)):
            shape(obj[0], depth + 1, max_depth)


def main():
    cfg = Config.load()
    client = ZhixueClient(cfg.token, cfg.uid)
    print("== check_token ==", client.check_token())

    print("\n== academic_years ==")
    years = client.academic_years()
    for y in years:
        print(f"  {y.code} {y.name} {y.begin_ms} {y.end_ms}")

    print("\n== exam list (first year, page1) ==")
    page = client._www_get(
        "/zhixuebao/report/exam/getUserExamList",
        {
            "pageIndex": 1,
            "pageSize": 3,
            "startSchoolYear": years[0].begin_ms,
            "endSchoolYear": years[0].end_ms,
        },
    )
    print("top keys:", list(page.keys()))
    shape(page.get("examList", [])[:1])

    exams = client.exams()
    print(f"\n== exams total: {len(exams)} ==")
    exam = exams[0]
    print("chosen exam:", exam.get("examId"), exam.get("examName"))
    print("\n== getRecentExam ==")
    shape(client.recent_exam())

    print("\n== getReportMain ==")
    main = client.report_main(exam["examId"])
    shape(main, max_depth=2)
    print("\n-- paperList[0] --")
    shape((main.get("paperList") or [None])[0], max_depth=2)


if __name__ == "__main__":
    main()

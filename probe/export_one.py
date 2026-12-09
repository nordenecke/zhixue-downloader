"""端到端导出一场考试，检查目录/图片/Markdown 是否正常。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zx.api import ZhixueClient  # noqa: E402
from zx.config import Config  # noqa: E402
from zx.export import ExportOptions, export_exam  # noqa: E402

KEY = "2027届高三年级期中模拟检测"


def main():
    cfg = Config.load()
    client = ZhixueClient(cfg.token, cfg.uid, log=print)
    exams = client.exams()
    exam = next((e for e in exams if KEY in str(e.get("examName"))), None)
    if exam is None:
        print("没找到考试", KEY)
        return 1
    out = Path(__file__).resolve().parent.parent / "out"
    result = export_exam(
        client,
        exam,
        out,
        ExportOptions(threads=6),
        log=print,
        progress=lambda d, t, m: None,
    )
    print("\nRESULT:", result.summary)
    print("exam.md:", result.exam_md)
    print("exam.json:", result.exam_json)
    print("failed:", result.failed_images[:5])
    for path in sorted(result.root.rglob("*")):
        rel = path.relative_to(result.root)
        size = path.stat().st_size if path.is_file() else 0
        print(f"  {'D' if path.is_dir() else 'F'} {rel} {size if size else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

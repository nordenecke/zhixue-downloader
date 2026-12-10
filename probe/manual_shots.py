"""给使用手册生成 GUI 截图：真实数据 + 只截窗口客户区。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from PIL import ImageGrab

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zx.api import ZhixueClient  # noqa: E402
from zx.config import Config  # noqa: E402
from zx.htmlmd import set_math_display  # noqa: E402
from zx.secretpaper import SecretPaperClient  # noqa: E402
import zx.gui as gui  # noqa: E402

OUT = Path("docs/images")


def shot(app, name: str, scale: float = 0.6) -> None:
    app.lift()
    app.attributes("-topmost", True)
    app.update()
    time.sleep(0.6)
    app.update()
    x, y = app.winfo_rootx(), app.winfo_rooty()
    w, h = app.winfo_width(), app.winfo_height()
    img = ImageGrab.grab(all_screens=True).crop((x, y, x + w, y + h))
    if scale != 1:
        img = img.resize((int(w * scale), int(h * scale)), 1)
    img.save(OUT / name)
    app.attributes("-topmost", False)
    print(f"{name} {img.size}")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = Config.load()
    set_math_display(bool(cfg.get("math_display", True)))
    client = ZhixueClient(cfg.token, cfg.uid, session_id=str(cfg.get("tlsysSessionId") or ""))
    app = gui.App(cfg)
    app.geometry("1180x760+0+0")
    app.update()

    # ① 考试列表
    years = client.academic_years()[:3]
    exams = []
    for year in years:
        exams.extend(client.iter_exams(year))
    app.exams = exams
    app.fill_exams()
    if exams:
        app.exam_tree.set_checked(exams[0]["examId"], True)
    app.notebook.select(0)
    shot(app, "01-exam.png")

    # ② 我的试卷
    rows = []
    for exam in exams[:10]:
        try:
            for paper in client.papers(exam["examId"]):
                rows.append((exam, paper))
        except Exception as exc:  # noqa: BLE001
            print("papers fail", exam.get("examName"), exc)
        if len(rows) >= 40:
            break
    app.paper_rows = rows
    app.fill_papers()
    app.notebook.select(1)
    shot(app, "02-papers.png")

    # ③ 错题本（真实扫描前 6 份）
    for _exam, paper in rows[:6]:
        pid = str(paper.get("paperId") or "")
        if not pid:
            continue
        try:
            topics = client.error_book(paper.get("examId") or _exam["examId"], pid)
            app.error_state[pid] = len(topics)
        except Exception:  # noqa: BLE001
            pass
    app.fill_error_tree()
    app.notebook.select(3)
    shot(app, "03-errors.png")

    # ④ 试卷库（全国）
    try:
        lib = SecretPaperClient(
            ax_token=str(cfg.get("axToken") or ""),
            ax_ui=str(cfg.get("axId") or ""),
        )
        lib_rows = []
        for paper in lib.iter_papers(province_id="881", grade_code="12", subject_code="02", limit=12):
            lib_rows.append(paper)
        app.lib_rows = lib_rows
        app.fill_library_tree()
    except Exception as exc:  # noqa: BLE001
        print("library fail", exc)
    app.notebook.select(2)
    shot(app, "04-library.png")

    # ⑤ 设置
    app.notebook.select(4)
    shot(app, "05-settings.png")

    # ⑥ 顶部登录条（裁一条，用在「登录态」小节）
    app.notebook.select(0)
    app.update()
    time.sleep(0.3)
    app.update()
    x, y = app.winfo_rootx(), app.winfo_rooty()
    bar = ImageGrab.grab(all_screens=True).crop((x, y + 30, x + app.winfo_width(), y + 130))
    bar.save(OUT / "06-login-bar.png")
    print("06-login-bar.png", bar.size)

    app._stop = True
    app.destroy()
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""非交互自测：多选（空格/全选/反选）、已选计数、重复导出策略、导出后清空。"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zx.config import Config  # noqa: E402
from zx.export import ExportOptions, _skip_existing  # noqa: E402
from zx.report import export_report  # noqa: E402

FAILS: list[str] = []


def ok(name: str, cond: bool, extra: str = "") -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {name}{('：' + extra) if extra and not cond else ''}")
    if not cond:
        FAILS.append(name)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="zx-sel-"))
    cfg = Config.load()
    cfg["output_dir"] = str(tmp)
    import zx.gui as g

    app = g.App(cfg)
    app.geometry("1180x760+0+0")
    app.update()
    try:
        # --- 1 我的试卷：塞 3 行 -------------------------------------------------
        exam = {"examId": "a" * 32, "examName": "测试考试", "examCreateDateTime": 1796054400000}
        papers = [
            {"paperId": f"p{i}", "paperName": f"测试卷{i}", "subjectCode": "02", "subjectName": "数学"}
            for i in range(1, 4)
        ]
        app.paper_rows = [(exam, p) for p in papers]
        app.fill_papers()
        app.update()
        tree = app.paper_tree
        ok("初始 0 选", tree.checked_count() == 0, str(tree.checked_count()))
        ok("计数含「已选 0」", "已选 0" in app.paper_count.cget("text"), app.paper_count.cget("text"))

        # --- 2 空格：高亮 2 行后整体勾选 ---------------------------------------
        iids = tree.visible_iids()
        tree.tree.selection_set(iids[0], iids[1])
        n = tree.toggle_selected()
        ok("空格切换 2 行", n == 2 and tree.checked_count() == 2, f"{n}/{tree.checked_count()}")
        n = tree.toggle_selected()
        ok("空格再按取消", n == 2 and tree.checked_count() == 0, str(tree.checked_count()))

        # --- 3 全选按钮：全选 → 全部取消 ---------------------------------------
        btn = app.btn_select_papers
        app._toggle_select_all(btn, tree, True)
        app.update()
        ok("全选后按钮变「全部取消」", btn.cget("text") == "全部取消", btn.cget("text"))
        ok("全选 3 行", tree.checked_count() == 3, str(tree.checked_count()))
        ok("计数含「已选 3」", "已选 3" in app.paper_count.cget("text"), app.paper_count.cget("text"))
        app._toggle_select_all(btn, tree, True)
        app.update()
        ok("再点变回全选", btn.cget("text").startswith("全选"), btn.cget("text"))
        ok("全部取消 0 选", tree.checked_count() == 0, str(tree.checked_count()))

        # --- 4 反选 -------------------------------------------------------------
        tree.set_checked(iids[0], True)
        tree.invert(True)
        ok("反选 1→2", tree.checked_count() == 2, str(tree.checked_count()))

        # --- 5 导出后清空 -------------------------------------------------------
        app._clear_paper_selection()
        app.update()
        ok("清空后 0 选", tree.checked_count() == 0, str(tree.checked_count()))
        ok("清空后计数 0", "已选 0" in app.paper_count.cget("text"), app.paper_count.cget("text"))

        # --- 6 重复导出：skip / overwrite --------------------------------------
        target = tmp / "dup"
        target.mkdir(parents=True)
        (target / "a.txt").write_text("x", encoding="utf-8")
        skip_opts = ExportOptions(formats=("md",), images=False, duplicate="skip")
        over_opts = ExportOptions(formats=("md",), images=False, duplicate="overwrite")
        logs: list[str] = []
        ok("skip 命中已存在目录", _skip_existing(target, skip_opts, logs.append) is True)
        ok("overwrite 不跳过", _skip_existing(target, over_opts, logs.append) is False)

        # 界面变量 → ExportOptions.duplicate 是否透传
        app.duplicate_var.set("skip")
        opts = app._export_options(sheets=True, errorbooks=False)
        ok("设置项透传到 ExportOptions", opts.duplicate == "skip", opts.duplicate)
        app.duplicate_var.set("overwrite")

        report = {
            "examId": "b" * 32, "examName": "重复导测试", "reportType": "exam",
            "date": "2026-12-01", "papers": [], "overview": [], "knowledge": [],
        }
        root = tmp / "rpt"
        r1 = export_report(report, root, skip_opts)
        r2 = export_report(report, root, skip_opts)
        ok("首份正常写盘", (not r1.skipped) and (r1.folder / "report.md").exists())
        ok("第二份按策略跳过", r2.skipped is True)
        r3 = export_report(report, root, over_opts)
        ok("overwrite 重新写", r3.skipped is False and (r3.folder / "report.md").exists())
    finally:
        app._stop = True
        app.destroy()

    print()
    if FAILS:
        print("失败 %d 项：%s" % (len(FAILS), "，".join(FAILS)))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())

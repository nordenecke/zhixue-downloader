"""无交互自测：不弹任何对话框，直接驱动 GUI 内部逻辑。

用法：python probe/ui_selftest.py
全部通过时退出码 0；有失败时打印失败项并退出 1。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zx.config import Config  # noqa: E402
import zx.gui as gui  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="zx-ui-"))
    import json

    # 用临时配置文件，绝不碰用户真实配置
    real = Config.load()
    cfg = Config(data=json.loads(json.dumps(dict(real))), path=tmp / "config.json")
    cfg["output_dir"] = str(tmp / "out")
    cfg["formats"] = ["json", "md"]

    # 不弹窗
    gui.messagebox.showinfo = lambda *a, **k: None
    gui.messagebox.showwarning = lambda *a, **k: None
    gui.messagebox.showerror = lambda *a, **k: None
    gui.messagebox.askyesno = lambda *a, **k: True
    gui.filedialog.askdirectory = lambda **k: str(tmp / "picked")

    opened: list[str] = []
    gui.os.startfile = lambda p: opened.append(str(p))  # type: ignore[assignment]

    print("[1] 构建窗口")
    app = gui.App(cfg)
    app.geometry("1180x760")
    app.update()
    check("窗口标题", "智学网" in app.title())
    check("图标文件存在", (Path(gui.__file__).parent / "assets" / "zx.ico").exists())
    check("登录菜单按钮", app.btn_login.cget("text").startswith("刷新登录态"))

    print("[2] 设置页选目录（即时生效） / 打开目录")
    app.choose_output_dir()
    check("目录已写入设置", str(app.dir_var.get()) == str(tmp / "picked"))
    check("写回 config", str(cfg.output_dir) == str(tmp / "picked"))
    check("记住最近导出目录", app._last_export_root == tmp / "picked")

    # 保存失败也不能影响本次切换
    original_save = cfg.save
    cfg.save = lambda: (_ for _ in ()).throw(PermissionError("WinError 5"))  # type: ignore
    gui.filedialog.askdirectory = lambda **k: str(tmp / "picked2")
    app.choose_output_dir()
    check("保存失败仍切换目录", str(app.dir_var.get()) == str(tmp / "picked2"))
    cfg.save = original_save  # type: ignore

    app.open_output_dir()
    check("打开的是设置里的目录", opened and opened[-1] == str(tmp / "picked2"), str(opened[-1:]))

    # 导出前不再弹选择框：导出入口直接读配置里的目录
    check("导出不再调用目录选择", not hasattr(app, "_pick_base_dir"))

    print("[3] 设置页分组")
    for name in ("dir_var", "json_var", "md_var", "docx_var", "pdf_var", "tree_var",
                 "math_display_var", "images_var", "threads_var", "delay_min_var",
                 "profile_var", "ax_token_var"):
        check(f"变量 {name}", hasattr(app, name))
    app.json_var.set(True)
    app.md_var.set(False)
    app.docx_var.set(True)
    app.pdf_var.set(False)
    app.tree_var.set(False)
    app.save_settings()
    check("保存格式", cfg.formats == ["json", "docx"], str(cfg.formats))
    check("保存目录树开关", cfg.get("tree_dirs") is False)

    print("[3b] 常驻操作条与恢复默认")
    app.notebook.select(5)
    app.update()
    check("保存条在可见区", bool(app.settings_hint.winfo_ismapped()))
    app.config_data["token"] = "keep-me"
    app.json_var.set(False)
    app.md_var.set(False)
    app.docx_var.set(True)
    app.delay_min_var.set(0.2)
    app.on_reset_defaults()
    app.update()
    check("恢复默认：JSON 回来了", app.json_var.get() is True)
    check("恢复默认：Word 取消", app.docx_var.get() is False)
    check("恢复默认：间隔复位", abs(float(app.delay_min_var.get()) - 0.35) < 1e-6)
    check("恢复默认：保留 token", app.config_data.get("token") == "keep-me")
    check("恢复默认：提示更新", "恢复默认" in app.settings_hint.cget("text"))

    print("[4] 依赖式按钮状态")
    check("考试导出初始禁用", str(app.btn_export_exams.cget("state")) == "disabled")
    check("试卷导出初始禁用", str(app.btn_export_papers.cget("state")) == "disabled")
    check("报告导出初始禁用", str(app.btn_export_reports.cget("state")) == "disabled")
    app.exams = [{"examId": "a" * 32, "examName": "测试考试", "examCreateDateTime": 1796054400000,
                  "examType": "exam", "score": 0, "standardTotalScore": 0}]
    app.fill_exams()
    check("考试导出已启用", str(app.btn_export_exams.cget("state")) == "normal")
    app.paper_rows = [(app.exams[0], {"paperId": "p1", "paperName": "测试卷(数学)",
                                      "subjectCode": "02", "subjectName": "数学",
                                      "userScore": 100, "standardScore": 150})]
    app.fill_papers()
    check("试卷导出已启用", str(app.btn_export_papers.cget("state")) == "normal")
    app.report_rows = [{"examId": "r1", "examName": "测试报告", "examType": "exam",
                        "examCreateDateTime": 1796054400000}]
    app.fill_report_tree()
    check("报告导出已启用", str(app.btn_export_reports.cget("state")) == "normal")
    app.fill_error_tree()
    check("错题本导出已启用", str(app.btn_export_errors.cget("state")) == "normal")

    print("[5] 筛选")
    app.paper_subject.set("数学")
    app.apply_paper_filter()
    check("按科目筛选", len(app.paper_tree.visible_iids()) == 1)
    app.report_kind.set("作业报告")
    app.apply_report_filter()
    check("按类型筛选", len(app.report_tree.visible_iids()) == 0)

    app._stop = True
    app.destroy()

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：" + "，".join(FAILS))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)

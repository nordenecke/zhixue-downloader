"""真导出：用 GUI 的导出选项导一份真实试卷（验证行内按钮背后的链路）。"""
import sys, shutil
sys.path.insert(0, ".")
from pathlib import Path
from zx.config import Config
import zx.gui as g
from zx.export import export_single_paper

app = g.App(Config.load())
app.update()
client = app._client()
year = next(y for y in client.academic_years() if y.code == "2026-2027")
exams = client.exams([year])
exam = next((e for e in exams if "期中模拟检测" in str(e.get("examName"))), exams[0])
papers = list(client.papers(exam["examId"]))
paper = next((p for p in papers if g.subject_of(p) == "物理"), papers[0])
print("选中:", exam["examName"], "/", paper.get("paperName"))

root = Path("out/gui_row_real")
shutil.rmtree(root, ignore_errors=True)
options = app._export_options(sheets=True, errorbooks=False)
print("格式:", options.formats, "tree:", options.tree, "grade:", options.grade)
res = export_single_paper(client, exam, paper, root, options, log=print)
for f in sorted(root.rglob("*")):
    if f.is_file():
        print(f"  {f.relative_to(root)}  {f.stat().st_size // 1024}KB")
app._stop = True
app.destroy()

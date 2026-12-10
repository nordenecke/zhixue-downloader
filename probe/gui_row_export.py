"""冒烟：三张表的行内导出按钮 + 依赖自检提示。"""
import sys, time
sys.path.insert(0, ".")
from zx import formats as fmt
from zx.config import Config
import zx.gui as g

# 1) 依赖自检：正常 / 全缺 两种文案
print("tools:", fmt.check_tools()["pdf_engine"], "tips:", fmt.missing_tools())
orig_p, orig_c = fmt.find_pandoc, fmt.find_chrome
fmt.find_pandoc = lambda: None  # type: ignore[assignment]
fmt.find_chrome = lambda: None  # type: ignore[assignment]
print("missing:", fmt.missing_tools())
fmt.find_pandoc, fmt.find_chrome = orig_p, orig_c

# 2) 三张表的导出列
app = g.App(Config.load())
app.update()
for name, tree in (("paper", app.paper_tree), ("error", app.error_tree)):
    print(f"{name}_tree op 列 ->", tree.column_id("op"))
app.exams = [{"examId": "a" * 32, "examName": "2027届高三年级期中模拟检测",
              "examCreateDateTime": 1796054400000, "examType": "monthlyExam"}]
app.fill_exams()
app.paper_rows = [(app.exams[0], {"paperId": "p1", "paperName": "期中模拟检测(数学)",
                                  "subjectCode": "02", "userScore": 127, "standardScore": 150})]
app.fill_papers()
print("paper 行数据:", app.paper_tree.tree.item(app.paper_tree.all_iids()[0], "values"))
print("error 行数据:", app.error_tree.tree.item(app.error_tree.all_iids()[0], "values"))

calls = []
app._export_items = lambda items, root, options, title: calls.append((title, len(items), root.name))
handled = app.paper_tree.on_cell_click(app.paper_tree.all_iids()[0], app.paper_tree.column_id("op"))
print("paper op click:", handled, calls[-1])
handled = app.error_tree.on_cell_click(app.error_tree.all_iids()[0], app.error_tree.column_id("op"))
print("error op click:", handled, calls[-1])
handled = app.paper_tree.on_cell_click(app.paper_tree.all_iids()[0], app.paper_tree.column_id("date"))
print("paper date click (应 False):", handled)

app.check_export_tools()
for _ in range(20):
    app.update(); time.sleep(0.03)
lines = [x for x in app.log_text.get("1.0", "end").splitlines() if x.strip()]
print("自检日志:", lines[-2:])
app._stop = True
app.destroy()

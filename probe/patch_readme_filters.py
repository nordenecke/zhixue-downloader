"""README：补上试卷库的新筛选维度说明。"""

from pathlib import Path

README = Path(__file__).resolve().parent.parent / "README.md"
text = README.read_text(encoding="utf-8")

OLD_ITEM = "2. **试卷库**：扫描所有考试的试卷（带 6 小时本地缓存），**「科目」下拉框可只看某一科**，再叠加关键词筛选，勾选任意几份单独导出。"
NEW_ITEM = (
    "2. **试卷库**：扫描所有考试的试卷（带 6 小时本地缓存），可按**年份 / 年级 / 地区 / 学校 / 学科 / 类型 / 关键词**"
    "七维筛选，勾选任意几份单独导出；「全部学年加载」会把 10 个学年一次性拉平（实测本账号 71 场考试 / 153 份试卷）。"
)

OLD_SECTION = """### 科目切换与批量选择"""
NEW_SECTION = """### 试卷库的筛选维度

| 维度 | 取值来源 | 备注 |
| --- | --- | --- |
| 年份 | 考试时间 | 2024 / 2025 / 2026 … |
| 年级 | 学校画像 `gradeName`；取不到时从考试名兜底（`高三年级`、`高二英语…`） | 同一账号会横跨高一/高二/高三 |
| 地区 | 学籍号前两位（320102027 → 江苏） | 需要会话 cookie 才能取到 |
| 学校 | 学校画像 `schoolName`（如「南京市第九中学」） | 同上 |
| 学科 | 试卷的 `subjectName` | 语文 → 数学 → 英语 → … |
| 类型 | `examType` 中文映射 | 周测 / 月考 / 期中 / 期末 / 统考 / 联考 |
| 关键词 | 考试名 + 试卷名 + 科目 | 边打边筛 |

- **数据源是「我的考试」**：智学网网页版没有试卷库，App 里的「试卷库」是移动端专有接口，网页登录态（家长/学生）调不到，所以这里的份数等于「本账号考试里出现过的试卷」。想扩大范围可把「学年范围」切到「全部学年」再加载。
- 年级/地区/学校来自 `/container/contact/parent/clazzs/`，这个接口只认网页会话 cookie（`tlsysSessionId` + `ui`），**点一次「从 Chrome 自动获取」**会顺带刷新它；只手动填 token 时这三项显示「未知」，筛选仍然可用。

### 科目切换与批量选择"""

for old, new, tag in (
    (OLD_ITEM, NEW_ITEM, "README 试卷库条目"),
    (OLD_SECTION, NEW_SECTION, "README 筛选维度小节"),
    (
        "- 试卷库/错题本只有「加载全部试卷」之后才有科目下拉框内容——科目是从已加载的试卷里统计出来的。",
        "- 试卷库/错题本的下拉框在「加载全部试卷」之后才有内容——选项是从已加载的试卷里统计出来的。\n"
        "- 智学网网页端没有「试卷库」入口（菜单只有 首页/网校/练习中心/错题本），App 版试卷库走移动端专有接口；"
        "本工具的试卷库 = 「我的考试」里出现过的试卷，不是全国题库。",
        "README 已知限制",
    ),
):
    if new.splitlines()[0] in text and old not in text:
        print(f"  · {tag} 已更新，跳过")
        continue
    if old not in text:
        raise SystemExit(f"找不到锚点：{tag}")
    text = text.replace(old, new, 1)
    print(f"  ✓ {tag}")

README.write_text(text, encoding="utf-8")
print("README 更新完成")

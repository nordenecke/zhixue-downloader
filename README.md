# 智学网下载器

[Github 仓库](https://github.com/levrium/zhixue-downloader) ｜ 原版：[levrium/zhixue-downloader](https://github.com/levrium/zhixue-downloader)

一个把智学网（zhixue.com）里的**作业文件、考试试卷、试卷库、学情报告、错题本**批量导出到本地的工具：
命令行 + 图形界面双入口，支持 Markdown / JSON 双格式，图片一起下载并在文档里就地引用；学情报告还可以体检缺漏、人工补录或用第三方 OCR / 搜题候选辅助补全，原始内容始终只读保留。

---

## 功能一览

> 所有批量下载都带**随机间隔 + 并发上限 + 退避重试 + 风控硬熔断**，遇到 429 或 token 失效会自动停下并提示，不会把账号刷进风控名单。

| 功能 | 说明 |
| --- | --- |
| 登录态自动获取 | 从本机 Chrome / Edge 通过 DevTools 协议直接读 Cookie 换 token，**不用手抄 cookie、不用装解密库** |
| 作业文件下载 | 题库作业 / 自由出题 / 习惯练习里的题目、答案、提交（图片/音频/视频/文档/文本） |
| 考试导出 | 一场考试 → `exam.md` + `exam.json` + 每科试卷子目录 |
| 试卷库(我的) | 跨考试批量导出「我的试卷」，支持关键词筛选 |
| 试卷库(全国) | 走 App 题库接口，按初中~高三 / 学科 / 年份 / 省份 / 城市筛选，批量下 PDF + 封面 |
| 错题本批量 | 只挑「有错题的卷」，导出题干、我的答案、正确答案、解析、知识点 |
| 四种导出格式 | JSON、Markdown+图片、Word、PDF 任意勾选，含 LaTeX 公式；图片统一放 `<文档名>.assets/`（Typora 风格） |
| 排版版 PDF | **文字 + 图片混排**（pandoc → HTML → Chrome 打印）：信息表、原卷扫描页、错题题干/公式/解析按顺序流式排版；答题卡扫描件按 A4 横版满页铺满并叠「n / 总页数」小页码，缺 pandoc/浏览器时自动退成「每图一页」 |
| 公式处理 | 站点把一条公式拆成多个 span，工具会合回一个 `$…$`（不再出现 `$a$$b$`）；**独占一行**的复杂公式再升成 `$$…$$` 供 Typora 渲染，句中公式保持行内 |
| 目录树 | 按 学科/年级/年份/地区 自动建目录（如 `数学/高三/2026/江苏省/`），缺哪级就少哪级 |
| 学情报告 | 合并考试与作业两个来源：考试成绩概览、逐题作答、错题明细、知识点掌握、作答原卷；作业按六类布局导出正确率或得分率、五态作答、题目与解析，英语/语文作文的 AI 点评拆成结构化字段；图片失效等情况明确降级 |
| 学情报告补全（v3.1.23） | 「报告体检与补全」页签：跨考试/作业检查原题、我的答案、参考答案、解析、知识点的缺漏；人工录入或内嵌照片生成独立补丁并预览最终稿；「补丁管理」支持修订、停用归档、恢复、导入导出便携包；可显式配置 OCR / 搜题服务，逐字段核对候选后才保存为 `photo_search` 补丁，默认全部不采纳 |
| 用户数据单向同步 | 把当前账号的**学情报告**与**错题本**（最近 3 个学年，不含全国试卷）增量同步到本地；同步前实际拉取列表并多选学科确认，按「学科 / 学年」分类，可按学科显示进度、预计剩余时间并单独中止，再次同步跳过已完成学科；默认启用高效模式（降低请求间隔、提高并发） |
| 图形界面 | 八页签：考试列表 / 我的试卷 / 试卷库(全国) / 学情报告 / 报告体检与补全 / 错题本 / 数据同步 / 设置；顶栏可一键同步；勾选行、全选反选、行内导出、进度与日志 |

### 导出的目录长这样

```
<导出根目录>/
├── 数学/高三/2026/2027届高三年级期中模拟检测(数学)/   # 单卷：学科/年级/年份/试卷名
│   ├── paper.md        # 原卷 + 错题本（题干/我的答案/答案/解析，$LaTeX$ 公式保留）
│   ├── paper.json      # 机器可读版，图片写成 "@/paper.assets/xxx.jpg"
│   ├── paper.docx      # Word（pandoc 转换，公式是 Word 原生公式）
│   ├── paper.pdf       # 排版版：文字与图片混排，扫描页横版满页
│   └── paper.assets/   # 所有图片：img_001_xxx.jpg …
└── 高三/2026/2027届高三年级期中模拟检测_0fa229c2/    # 整场：年级/年份/考试名_短ID
    ├── exam.md / exam.json / exam.pdf              # 考试总览 + 合订本
    ├── 数学/02_2027届高三年级期中模拟检测(数学)/paper.*
    └── 语文/01_…/paper.*
```

`paper.md` 里图片写成 `![原卷第1页](paper.assets/img_003_xxx.jpg)`，Typora / Obsidian / VS Code 打开即可显示；
`json` 里同一张图写作 `"@/paper.assets/img_003_xxx.jpg"`（`@/` 表示「文档所在目录」）。

---

## 运行环境

- Windows（登录态自动获取依赖本机 Chrome/Edge；纯手动填 token 的话其他系统也能跑）
- Python 3.10+（v3.1.24 起随包 PyMuPDF 1.26.7 要求 3.10+；本机实测 3.14）
- 依赖：`pip install requests tqdm pymupdf`
  - 图形界面额外需要 `tkinter`（Windows 官方 Python 自带）
  - 从 Chrome 读登录态额外需要 `websocket-client`（`pip install websocket-client`）
  - 导出 Word 需要 **pandoc**（`winget install JohnMacFarlane.Pandoc`，或官网装完确保在 PATH）
  - 导出 PDF 排版版需要 **pandoc + 一个 Chromium 内核浏览器**（Chrome / Edge，已装则自动找到；
    也可以 `set ZX_CHROME=D:\\path\\chrome.exe` 指定）
  - 没有 Chrome 时自动回退 **WeasyPrint**：`pip install weasyprint`（Windows 还需 GTK 运行时，装起来麻烦，不推荐）
  - 处理图片/拼图片版 PDF 需要 **PyMuPDF**（`pip install pymupdf`），已在上面的依赖里

装完可以自检：

```bash
python zhixue_downloader.py status      # 末尾会打印「导出依赖」是否齐全
```

图形界面启动 0.4 秒后也会在日志里自查一次，缺什么会直接给安装命令（JSON/Markdown 不受影响）。

---

## 快速开始

```bash
# 0) 安装依赖
pip install requests tqdm pymupdf websocket-client

# 1) 登录（会打开一个专用浏览器窗口，登录后自动抓取并写入配置）
python zhixue_downloader.py login

# 2) 看看有哪些考试
python zhixue_downloader.py exams

# 3) 导出最近一场考试全部内容
python zhixue_downloader.py export-exam --index 1

# 4) 或者打开图形界面慢慢挑
python zhixue_downloader.py --gui
```

不带任何参数运行时，进入**原版的交互式作业下载流程**（学科 → 状态 → 作业列表 → 文件列表 → 保存）。

---

## 导出格式（JSON / Markdown / Word / PDF）

「设置 → 导出内容」里勾选，**试卷、错题本、整场考试、试卷库(全国) 全部生效**；命令行用 `--formats`。

**公式排版**：「设置 → 公式排版」控制 Markdown 里的公式写法，默认开启——

| 开关 | Markdown 效果 |
| --- | --- |
| 开（默认） | **独占一行**且满足「含 `\\begin{}`/`\\displaystyle`，或 ≥2 个 `\\frac`，或长度 ≥ 60 字符，或 `\\sum`/`\\int` 与分式同时出现」的公式，转成行间 `$$…$$`（Typora 里能看清分式层次）；`$\theta$`、`$a=3$` 这类短公式仍是行内 |
| 关 | 全部保持行内 `$…$`，一句里的公式不换行、不打断句子 |

命令行：`--math-display` / `--no-math-display`（不写就跟随配置文件里的 `math_display`）。作用于 `export-exam / export-papers / export-errors`；`library` 生成的 md 只有标题、封面和链接，不含公式，所以不带该开关。

| 格式 | 产物 | 说明 |
| --- | --- | --- |
| JSON | `*.json` | 原始字段全保留；图片写成 `"@/<文档名>.assets/img_001.jpg"`（`@/` = 文档所在目录） |
| Markdown | `*.md` | Typora 风格，图片放同目录的 `<文档名>.assets/`，正文相对路径引用；`$...$` LaTeX 原样保留 |
| Word | `*.docx` | 由同名 Markdown 经 pandoc 转换，公式转成 **Word 原生公式**（可编辑），图片一并嵌入 |
| PDF | `*.pdf` | 考试/试卷：**文字+图片混排的排版版**（pandoc → HTML → Chrome 打印），标题、信息表、原卷扫描图、错题题干/公式/解析图按顺序流式排版；**每页扫描图独占一页且按 A4 横版满页铺满**（原卷扫描件长宽比≈A4 横版，零页边距、无留白；封面/错题本等文字页仍是 A4 竖版，实现方式是纵向段与横向段分别渲染再合并，横版页右下角叠一个很小的「n / 总页数」水印，不影响满页）；试卷库：服务端原始 PDF |
| | | **整场考试**额外产出 `exam.pdf` 合订本：封面 + 科目成绩表，然后按科目顺序把各科试卷（含原卷、错题本）依次排进去，每科另起一页 |
| | | 没有 pandoc/浏览器时，退化成「封面 + 每张图一页」的图片版 |

**目录树**（默认开）：按 `学科/年级/年份/地区` 逐级建目录，缺哪一级就跳过。例如

```
导出根/
  数学/高三/2026/江苏省/2026年江苏省高考数学模拟卷.{pdf,md,json,docx} + .assets/
  2026/2027届高三…期中检测/数学/02_…(数学)/paper.*      # 整场考试：年级/年份在考试层，学科在试卷层
```

命令行：

```bash
# 四种格式全要
python zhixue_downloader.py export-exam --index 1 --formats json md docx pdf

# 不要目录树（回到 考试名_短ID/科目_试卷名/ 的老结构）
python zhixue_downloader.py export-exam --index 1 --no-tree

# 试卷库(全国)：PDF 是原件，另外再给 md/json/docx
python zhixue_downloader.py library --province 江苏 --grade 高三 --subject 数学 \
       --limit 5 --formats json md docx --out out/paperlib
```

> Word 依赖 pandoc（`pandoc -v` 能跑就行）；PDF 排版版依赖 pandoc + Chrome/Edge。
> 任意一种失败只记日志、不影响其它格式（PDF 排版失败还会自动退成图片版）。

## 命令行

```
python zhixue_downloader.py [--config 路径] [--gui]

子命令：
  login          从本机 Chrome 自动获取登录态
  status         查看配置、token 有效期、校验结果
  exams          列出最近 N 个学年的考试
  export-exam    导出整场考试（含各科试卷与错题本）
  papers         列出「我的试卷」（可按学科/年级/年份/地区/类型/学校过滤）
  errors         列出「有错题本的试卷」
  export-papers  批量导出「我的试卷」
  library        下载 App 试卷库（全国题库，PDF+封面+清单）
  export-errors  批量导出错题本（只含有错题的卷）
  reports        列出学情报告（考试报告 / 作业报告）
  export-reports 批量导出学情报告（概览+逐题+错题+知识点+原卷）
  sync           单向同步当前用户最近 3 学年的学情报告与错题本到本地（增量，不含全国试卷）
```

公共参数（`exams` / `export-*` 都支持）：

| 参数 | 说明 |
| --- | --- |
| `--years N` | 扫描最近几个学年，默认 3，`0` 表示全部 |
| `--root DIR` | 导出目录，默认取配置里的 `output_dir` |
| `--formats json md` | 导出格式，默认两种都要 |
| `--no-images` | 不下载图片，只保留原始链接（省流量） |
| `--no-sheets` | 不下载答题卡原卷 |
| `--no-errors` | 不导出错题本 |
| `--threads N` | 图片并发数，默认 6 |
| `--no-tree` | 不按 学科/年级/年份/地区 建目录树，直接平铺 |
| `--math-display` / `--no-math-display` | 是否把整行复杂公式升成 `$$…$$`（默认跟随配置） |
| `--json` / `--json-raw` | 只输出 JSON（日志走 stderr）便于管道；`--json-raw` 保留中文不转义 |
| `--ids-from FILE|-` | 从文件或 stdin 的 JSON/ids 读试卷 id（配合 `papers --json \|`） |
| `--limit N` / `--all` / `--ids 前缀,…` / `--index 1,3-5` | 限量 / 全量 / 按短 id / 按列表行号挑选 |

### 学情报告（`reports` / `export-reports`）

```powershell
# 看有哪些报告（默认只列考试报告）
python zhixue_downloader.py reports --years 1 --limit 20

# 作业报告也一起列
python zhixue_downloader.py reports --years 1 --type both --json

# 批量导出：考试+作业，Markdown + PDF
python zhixue_downloader.py export-reports --all --type both --years 1 `
  --formats md pdf --root D:\zhixue\学情报告

# 管道：只要 12 月的
python zhixue_downloader.py reports --years 1 --json |
  ConvertFrom-Json | Where-Object { $_.date -like "2026-12*" } | ConvertTo-Json |
  python zhixue_downloader.py export-reports --ids-from - --formats md
```

| 参数 | 说明 |
| --- | --- |
| `--type exam\|homework\|both` | 考试报告 / 作业报告 / 两类都要，默认 `exam` |
| `--keyword 文本` | 按报告名称过滤 |
| `--no-topics` | 不请求题级明细（快，但只有概览） |

产物：`学情报告/考试报告/2026-07-23/<考试名>_<id8>/report.md`（+ json/docx/pdf、`assets/` 图片），

> 英语写作/作文报告：`getPpytReport` 一次返回全部点评内容，`report.md` 按手机四个页签展开
> （一、个性点评（内容/词汇语法/篇章结构/卷面+等级）→ 二、作文原文（OCR/原卷图/好词/好句）→ 三、逐句批改
> → 四、单句润色（写作阶段/结构润色/语言润色）→ 全文润色）；`report.json` 顶层带 `composition_tabs` 结构化字段
> （personality / original / sentence_correction / sentence_polish / full_polish，外加 score/student）。
> 语文作文（`ai_hw_composition`）走 ali-bg `findStuReport`，`report.md` 按手机页签展开：
> 一、总评（+ 写作建议）→ 二、全文润色（全文建议 5 项 + 逐段原文/润色对照）→ 三、原文点评（原卷图 + OCR 原文
> + 片段点评：标题/开头/未满足要求/佳句/结尾 + 字词纠错）→ 四、写作点评（基础等级/发展等级）；
> `report.json` 顶层 `composition_tabs` 的 `engine` 为 `cn`，字段为 overall / full_polish / original / writing / requirement；
> 原始响应另存 `cn_composition_analysis`。


内容包括 成绩概览（班级/年级排名）、逐题作答表（题型/难度/得分/年级均分/我的答案/正确答案/知识点）、
错题明细（题干/答案/解析/配图）、知识点掌握表、作答原卷逐页图。

> **作业报告 `report.json` 的结构化正文**（`schema_version: 1`，不依赖 Markdown 文本，可直接供程序读取）：
>
> - `questions[]`：按页面题号顺序，每个原始小问一条自包含记录。`number` 题号、`question_type` 题型、
>   `status` 英文状态枚举（`correct` / `wrong` / `partial` / `unsubmitted` / `ungraded` / `unknown`）及
>   `status_label` 平台中文状态、`score.student` / `score.standard` 数值分、`knowledge_points` 知识点列表；
>   `group_index` / `group_size` 标出同题组（共用材料或图片的小问，共同题面/答案按小问保留，便于逐题消费）。
> - 每条 `questions[]` 都有 `question`（题目）、`my_answer`（学生作答）、`reference_answer`（参考答案）、
>   `analysis`（解析）四个固定对象，各为 `{"text": "纯文本", "markdown": "公式/排版文本", "images": ["paper.assets/…或 URL"]}`；
>   没有内容时仍保留三个字段（空字符串/空列表）。`text` 可直接全文检索/统计，`markdown` 可交给公式渲染器。
> - `original_papers`：`answer_sheets` 答题卡原卷页、`student_answer_pages` 智批作业的整页作答原卷、
>   `marked_answer_pages` 平台标注答案页，均为图片路径/URL 列表。非整页的题目裁图/作答裁图保留在对应小问的
>   `question.images` / `my_answer.images` 中；同页多小问的整页图只在 `original_papers` 去重列出，同时仍挂回各小题。
> - 重新导出旧版保存的报告时，也会从原始响应补齐这些字段，并把其中的图片一并本地化。

**解析缺失时的处理**（作业报告常见）：老师没发布解析的卷子**不会被跳过**——
1. 报告顶部一条醒目提示，写明哪些科目、共几题缺解析；
2. 「题目作答」表**照常输出**，多一列「解析」：有解析写 `✓`，没有写 `解析暂缺`；
   连题级数据都拿不到的卷子，用 `getAnswerInfo` 的题号/题型/难度/得分补成占位行；
3. 「错题明细」逐题保留，缺解析的题在块尾标 `> ⚠ 解析暂缺：平台未发布本题解析，需用户补充`；
4. 概览与「作答原卷」完全不受影响；JSON 里同时给出 `analysisMissing` / `missingTopics` 便于二次处理。

限速参数（全局，所有子命令都认，用来防封号）：

| 参数 | 说明 |
| --- | --- |
| `--delay-min 0.35` | 请求之间的最小间隔（秒） |
| `--delay-max 1.1` | 最大间隔（秒），每个请求在两者之间随机 |
| `--concurrency 2` | 同时在飞的请求数上限 |
| `--retries 4` | 失败重试次数（指数退避） |

`export-exam` 选考试三选一：`--index 3`（按 `exams` 的序号）、`--id <examId>`、`--keyword 期中`。
`export-papers` / `export-errors` 支持 `--all`（默认行为）、`--ids <前缀,前缀>`、`--index 1,3-5`、
`--keyword` 过滤和 `--limit N` 限量。

### 用户数据单向同步（`sync`）

把当前账号自己的**学情报告**与**错题本**单向同步到本地目录（只读取平台，不回写），
不包含「试卷库(全国)」的任何数据，也不做学科过滤：覆盖账号下全部学科、最近 3 个学年（含当前学年）。

```powershell
# 增量同步到配置里的 sync_dir，格式取配置 sync_formats（默认 json + md）
python zhixue_downloader.py sync

# 临时指定目录与格式（json / md / docx / pdf 任意组合）
python zhixue_downloader.py sync --root D:\zhixue\sync --formats md json

# 忽略已有状态，全部重新导出
python zhixue_downloader.py sync --full
```

产物结构（第一层按学科，第二层按学年）：

```
<同步目录>/
├── 学情报告/<学科>/<学年>/考试报告/<日期>/<考试名>_<短ID>/report.{json,md,docx,pdf}
├── 学情报告/<学科>/<学年>/作业报告/<日期>/<作业名>_<短ID>/report.*
├── 错题本/<学科>/<学年>/<日期>_<考试名>_<试卷名>_<短ID>/paper.*
└── .sync_state.json     # 增量状态：每条内容的指纹与已落盘文件
```

- 多学科的一场考试会按学科拆分到各自目录，每份只保留该学科的试卷并重新合计分数。
- 增量判定基于列表/试卷元数据指纹 + 本地文件是否存在；只重新抓取和重写发生变化、缺失或格式变更的部分，
  未变化的内容不重复请求详情、不改写文件。
- 没有错题的试卷不生成错题目录；如果旧错题被清空，会删除本地旧输出。
- 图形界面顶栏、「数据同步」页签和「设置 → 8 数据同步」里的同步按钮统一叫「立即同步」，**都是同一个动作**：
  先保存设置、实际拉取最近 3 学年的列表，
  再弹出确认框展示确切的学年列表和可多选的学科（含各科学情报告/错题本份数、上次状态），
  确认后才开始。已完成的学科默认不勾选并自动跳过，待同步/上次中止的学科可继续。
- 是否重新拉取列表由「刷新列表」或「刷新列表（忽略缓存重新拉取）」控制，与点哪个入口无关。
- 同步过程按学科分别显示进度条、已完成份数/已知总份数百分比、动态预计剩余时间与汇总；
  每个学科有独立的「中止本学科」按钮，中止后该学科标记为「已中止」，其他学科照常完成；
  底部「中止」可停止整个任务。再次同步只处理未完成或上次被中止的学科，已完成的学科跳过。
- 命令行 `sync` 也会先打印确切的学年与学科范围并询问确认（加 `--yes` 跳过确认，脚本可加
  `--subjects 数学 物理` 只同步指定学科）；`--full` 忽略“已完成学科”状态全部重导。
- 状态文件 `.sync_state.json` 损坏时会自动重建（随之全量重导）；单条失败不影响其他条目，
  失败条目保留旧输出与旧状态，下次同步自动重试。
- 性能：`sync` 默认启用**高效模式**（接口并发 6、请求间隔 0~0.02 秒；图片线程 12、图片并发 8），
  适用于同步场景下已登录用户的正常分页读取；同步页签与「设置 → 数据同步」可关闭高效模式，回到普通限速。
  高效模式下仍保留 429/风控/登录失效的立即熔断与其他请求中止，以及对网络抖动/5xx 的退避重试。
  可用 `--no-fast` 临时关闭、`--fast-concurrency 8` 调整并发；配置项见下方 `sync_fast_*`。

### 筛选维度（与图形界面完全一致）

`export-papers` / `export-errors` 与 GUI 的「我的试卷 / 错题本」用同一套维度，多个值用逗号分隔：

| 参数 | 说明 | 例 |
| --- | --- | --- |
| `--subject` | 学科 | `--subject 数学,物理` |
| `--grade` | 年级 | `--grade 高三` |
| `--exam-year` | 年份 | `--exam-year 2025,2026` |
| `--region` | 地区（按学校名匹配） | `--region 江苏` |
| `--school` | 学校名 | `--school 第九中学` |
| `--type` | 类型 | `--type 月考,周测` |

### 管道与过滤联动

`--json` 输出**纯 JSON 到 stdout**（日志走 stderr），可以直接喂给下一个命令：

```powershell
# 先看有哪些物理卷
.\dist\zhixue-cli.exe papers --subject 物理 --json

# 只导出数学前 5 份，接着喂给导出命令（--ids-from - 从 stdin 读）
.\dist\zhixue-cli.exe papers --subject 数学 --limit 5 --json |
  .\dist\zhixue-cli.exe export-papers --ids-from - --formats md --root out\math

# 用 PowerShell 自己过滤：只要 2026 年的、含「周测」的
.\dist\zhixue-cli.exe papers --json | ConvertFrom-Json |
  Where-Object { $_.examName -like '*周测*' } |
  ConvertTo-Json | .\dist\zhixue-cli.exe export-papers --ids-from - --formats pdf

# 只取 id 列，配 xargs / ForEach-Object
.\dist\zhixue-cli.exe errors --json | ConvertFrom-Json | % { $_.paperId }
```

> `--json-raw` 关闭 ASCII 转义（默认 `\u4e00` 形式，PowerShell/cmd 里更安全）。

退出码：`0` 成功、`2` 用法/配置错误、`3` 登录态失效或接口失败、`4` 导出失败、`5` 触发限流或风控自动停止。

---

## 打包成 exe（发布版）

```
pip install -r requirements.txt pyinstaller
python build_exe.py                 # 两个都打：dist\zhixue-cli.exe + dist\zhixue-gui.exe
python build_exe.py --only cli      # 只打命令行版
python build_exe.py --only gui      # 只打图形版
```

打出来的东西：

| 文件 | 体积（参考） | 说明 |
| --- | --- | --- |
| `dist\zhixue-cli.exe` | 约 43 MB | 命令行版，控制台程序，参数与源码版完全一致 |
| `dist\zhixue-gui.exe` | 约 47 MB | 图形版，无控制台，双击即用 |

重新打包前先关掉正在运行的 `zhixue-cli.exe` / `zhixue-gui.exe`，否则会报 `PermissionError: ... dist\zhixue-cli.exe`。

打包要点：

- **Python 依赖已全部打进 exe**（requests / PyMuPDF / tqdm / tkinter / websocket-client 等），目标机不需要装 Python。
- **pandoc 和 Chrome 是外部程序，不打进 exe**：Word 导出需要 pandoc，PDF 排版需要 pandoc + 本机 Chrome。目标机缺它们时 Word/PDF 会自动降级（Word→无、PDF→图片版），并在报告里说明原因。
- 试卷库默认有条数上限（避免触发上游风控），要跑全量时设 `ZX_LIBRARY_SCALE=3000` 或更大。
- 配置默认读 **exe 所在目录的 `zhixue_config.json`**（其次当前目录、`~/.zhixue-downloader/`），也可以 `zhixue-cli.exe --config D:\path\cfg.json status`；GUI 在「设置」页保存。
- **单文件 exe 首次启动会解压到 `%TEMP%`**：如果被杀软/组策略挡住会报 `Could not create temporary directory!`，指定一个可写目录即可：
  ```powershell
  setx TMP "D:\tmp" & setx TEMP "D:\tmp"      # 或者临时：$env:TMP="D:\tmp"
  ```
- 打包产物在 `dist/`、中间件在 `build/`，两个目录都已 `.gitignore`。

## 发布前校验（PowerShell）

```powershell
$env:TMP = "$PWD\out\.tmp"; New-Item -ItemType Directory -Force $env:TMP | Out-Null

# 1) 程序能起来、版本对
.\dist\zhixue-cli.exe --version
.\dist\zhixue-gui.exe                       # 能出现窗口即通过

# 2) 配置与登录态
.\dist\zhixue-cli.exe status

# 3) JSON 输出可以被 PowerShell 解析（管道契约）
(.\dist\zhixue-cli.exe papers --limit 3 --json | ConvertFrom-Json).Count

# 4) 管道联动：上游列表 → 下游导出
.\dist\zhixue-cli.exe papers --subject 物理 --limit 2 --json |
  .\dist\zhixue-cli.exe export-papers --ids-from - --formats md --root out\verify-pipe

# 5) 外部依赖是否齐全
.\dist\zhixue-cli.exe status | Select-String "导出依赖"
```

通过标准：

| 检查项 | 期望 |
| --- | --- |
| `--version` | 打印 `智学网下载器 3.0` |
| GUI 启动 | 窗口出现、日志显示「导出环境就绪」 |
| `status` | 「登录态：有效」「校验：通过」 |
| JSON 管道 | 数字 > 0，无 BOM、无中文提示混入 |
| 管道导出 | `out\verify-pipe` 下出现 md 文件，返回码 0 |
| 依赖自检 | 「Word 用 pandoc，PDF 用 pandoc + Chrome」 |

验收结果与问题清单见 [docs/发布评估报告.md](docs/发布评估报告.md)；**面向使用者的图文教程见 [docs/产品使用手册.md](docs/产品使用手册.md)**（同目录另有一份排版好的 `产品使用手册.pdf`，可直接打印/分发）。

## 管道与筛选联动

命令行版所有「列表类」命令都支持 `--json`，可以直接接到别的命令上：

```powershell
# 用 powershell 过滤再导出
.\zhixue-cli.exe papers --json | ConvertFrom-Json |
  Where-Object { $_.subject -eq "物理" -and $_.year -eq "2026" } |
  ForEach-Object { $_.paperId } | Set-Content ids.txt
.\zhixue-cli.exe export-papers --ids-from ids.txt --formats md

# 一条管道走完
.\zhixue-cli.exe papers --grade 高三 --year 2026 --json |
  .\zhixue-cli.exe export-papers --ids-from - --formats md docx --root out\pipe

# 文档/错题本同理
.\zhixue-cli.exe errors --json | .\zhixue-cli.exe export-errors --ids-from - --formats pdf --root out\err
```

约定：

- `--json` 输出**纯 JSON**（提示信息走 stderr），可直接 `ConvertFrom-Json`；中文默认转义（`\u4e2d`），要原样中文加 `--json-raw`。
- `--ids-from -` 从 stdin 读 JSON（数组、`{"rows": [...]}`、`{"papers": [...]}` 都认）或 ids 文本；也可以用 `--index 1,3-5` 按行号选。
- 返回码：`0` 成功、`2` 参数/配置错误、`3` 登录态失效或限流中止、`5` 被风控中止（稍后重试）。

## 图形界面

`python zhixue_downloader.py --gui`，六个页签：

1. **考试列表**：选学年范围 → 加载考试 → 勾选 → 导出选中（整场）。
2. **我的试卷**：扫描所有考试的试卷（带 6 小时本地缓存），可按**年份 / 年级 / 地区 / 学校 / 学科 / 类型 / 关键词**七维筛选，勾选任意几份单独导出；「全部学年加载」会把 10 个学年一次性拉平（实测本账号 71 场考试 / 153 份试卷）。
3. **试卷库(全国)**：App 题库，按 省份 / 城市 / 年份 / 年级 / 学科 / 关键词 筛选，勾选后批量下 PDF+封面并生成清单（见下节）。
4. **学情报告**：一键加载近 1/2/3 学年的报告（本账号近 1 学年实测 **300 条**：考试报告 24 + 作业报告 276），
   按类型/关键词筛，勾选后批量导出；每份报告含 成绩概览（班级/年级排名）、逐题作答表（题型/难度/得分/年级均分/我的答案/正确答案）、
   错题明细、知识点掌握、作答原卷。数据来自 App 的 `api-parentReport` 接口，**用网页登录态即可**，不需要另外的 App 账号。
5. **错题本**：扫描哪些卷真的有错题，只导出这些；同样带「科目」下拉框。
6. **设置**：导出目录、格式、是否下图片/原卷/错题本、并发数、Chrome 配置目录、**试卷库 token（AT / AX-UI + 从抓包提取）**。

顶部显示登录态（剩余时长/到期时间），右侧「从 Chrome 自动获取」「手动填 Token」「校验」三个按钮。

### 我的试卷的筛选维度

| 维度 | 取值来源 | 备注 |
| --- | --- | --- |
| 年份 | 考试时间 | 2024 / 2025 / 2026 … |
| 年级 | 学校画像 `gradeName`；取不到时从考试名兜底（`高三年级`、`高二英语…`） | 同一账号会横跨高一/高二/高三 |
| 地区 | 学籍号前两位（320102027 → 江苏） | 需要会话 cookie 才能取到 |
| 学校 | 学校画像 `schoolName`（如「南京市第九中学」） | 同上 |
| 学科 | 试卷的 `subjectName` | 语文 → 数学 → 英语 → … |
| 类型 | `examType` 中文映射 | 周测 / 月考 / 期中 / 期末 / 统考 / 联考 |
| 关键词 | 考试名 + 试卷名 + 科目 | 边打边筛 |

- **数据源是「我的考试」**：这一页的份数等于「本账号考试里出现过的试卷」（实测 71 场考试 / 153 份试卷）。想要全国题库请用下一节的「试卷库(全国)」。
- 年级/地区/学校来自 `/container/contact/parent/clazzs/`，这个接口只认网页会话 cookie（`tlsysSessionId` + `ui`），**点一次「从 Chrome 自动获取」**会顺带刷新它；只手动填 token 时这三项显示「未知」，筛选仍然可用。

### 试卷库(全国)：App 题库

每行最右边有「导出」列，点一下只下这一份（勾选多行再点「导出选中试卷」则批量）；按当前格式设置与目录树规则输出。

App 里的试卷库是移动端接口（`api.zzclass.com/api-rr/secretpaper/zx/*`），网页登录态调不到，需要抓一次手机上的请求拿到 **AT**（JWT，约 10 天有效）与 **AX-UI**（设备号）：

```bash
# 1. 抓包（手机连代理 → 装好 mitmproxy 证书 → App 里点一遍试卷库）
probe/run_capture.cmd --decrypt

# 2. 从最新抓包提取 token，写入 zhixue_config.json
python zhixue_downloader.py library --harvest "probe/cap/<时间戳>"

# 3. 命令行下载（省份是必填维度；不给省份就逐省遍历）
python zhixue_downloader.py library --province 江苏 --grade 高三 --subject 数学 --limit 20
python zhixue_downloader.py library --province 江苏 --list-only      # 只看清单
```

图形界面里就在 **试卷库(全国)** 页：`加载筛选项` → 选 省份/城市/年份/年级/学科 → `查询试卷` → 勾选 → `导出选中试卷`；token 过期时到 **设置 → 试卷库 token → 从抓包提取** 重新提取即可。

| 维度 | 取值 | 说明 |
| --- | --- | --- |
| 省份 | 34 个省级行政区 | **接口必填**；选「全部」时逐个省查（较慢） |
| 城市 | 随省份联动 | 34 省各自的城市列表 |
| 年份 | 2026年 / 2025年 / 2024年 / 2023年 / 更早 | 与「学年」不是一回事 |
| 年级 | 七年级 ~ 高三（6 档） | 覆盖初中与高中 |
| 学科 | 数学 / 语文 / 英语 / 物理 / 化学 / 生物 / 地理 / 科学 | 接口只给 8 科 |
| 关键词 | 试卷标题 | 本地过滤 |

产物目录（与「我的试卷」同一个导出目录）：

```
paperlib/
├── index.json                   # 全量元数据（paperId/code/题数/总分/文件路径…）
├── index.md                     # 表格清单，PDF 与封面都是可点链接
└── 江苏省/高三/数学/
    ├── 2026年江苏省高考数学模拟卷.pdf
    ├── 2026年江苏省高考数学模拟卷_封面.png
    └── 2026年江苏省高考数学模拟卷_a23fb786.pdf   # 同名不同卷自动加 id 后缀
```

- 一个省份 + 一个学科 + 一个年级实测 42 份（江苏·高三·数学），全国同条件预计上百份；GUI 单次查询上限 200 份，命令行用 `--limit` 控制。
- `AT` 约 10 天过期（JWT `exp`），过期后接口返回 `3001 token已过期`，重新抓包一次再「从抓包提取」。
- 只下了 PDF 与封面；答案/解析在 `getSecretPaperInfo` 的 `topicInfos` 里，暂未展开成 Markdown。

### 行内「导出」按钮

三张列表（我的试卷 / 试卷库(全国) / 错题本）每行末尾都有 `导出` 单元格，**单击就导出这一份**
（走设置页里勾选的全部格式与目录树规则），不用勾选、不打断你翻页；`全选(当前筛选) → 导出选中` 仍是批量入口。

### 科目切换与批量选择

- **科目下拉框**（试卷库 / 错题本各一个）：选项由已加载的试卷动态生成，顺序为 语文 → 数学 → 英语 → 物理 → 化学 → 生物 → 政治 → 历史 → 地理 → ……，最后带「全部科目」。
- 切科目只改变**显示范围**，不会清掉别的科目上已经勾选的行；右上角计数会同时显示「显示 X / 总数 · 已选 Y」，导出时按「已选」走。
- 「全选(当前筛选)」只勾当前筛选出来的行；当当前筛选结果**全部已选**时，这个按钮会变成「全部取消」，
  再点一次就清空这批；旁边另有「反选」。

### 高分辨率屏幕（字发虚）

程序启动时会把进程声明为 Per-Monitor DPI Aware，并按实际 DPI 设置 Tk 缩放、行高、列宽与窗口尺寸，所以 125%/150%/200% 缩放下文字是原生清晰的，不再是整窗位图拉伸。窗口大小取 `1180×760 × 缩放比` 与屏幕可用区域的 94% 二者较小者，并自动居中。

---

## 界面组织（v3.1.23）

- **顶部三行**：第一行账号（登录态 / UID）+ 右侧 `刷新登录态 ▾`（菜单：从 Edge 自动打开 / 脚本启动 Edge /
  从 Chrome 自动打开 / 脚本启动 Chrome / 手动填 Token）、`立即同步`与 `校验`；第二行是三步流程提示；
  第三行是账号操作的文字结果提示（成功 / 失败 / 未完成 / 无需刷新，用颜色区分），结果也会同时记入底部日志。
- **刷新不会白开浏览器**：「从 Edge / Chrome 自动打开」先向平台确认当前登录态；有效就提示「无需刷新」，
  只有平台明确判定失效才启动浏览器，新登录态通过平台校验后才保存。网络或限流导致无法确认时提示
  「刷新未执行」，不会把网络错误当成登录失效，也不会覆盖原有登录态。
- **八个页签**：考试列表 / 我的试卷 / 试卷库(全国) / 学情报告 / **报告体检与补全** / 错题本 / 数据同步 / 设置。学情报告页的「缺漏体检 / 人工补录…」也可直接切到补全工作台。
- **依赖可见**：数据没加载时「导出」按钮是灰的，加载后才亮。
- **设置页**按 1~8 编号分区：导出位置 → 导出格式 → 导出内容 → 目录结构 → 网络与限速 → 登录与浏览器 →
  试卷库 token → 数据同步（同步目录、输出格式、高效模式、立即同步）；每区只放一类东西。
- **导出目录**：直接用设置里的目录（不再每次弹框）；「打开导出目录」打开的是设置里的那个目录，
  导出过程中若发生自动回退，则打开最近一次实际使用的目录。
- **设置页底部常驻条**：保存设置 / 恢复默认 / 打开导出目录 始终可见（不随内容滚动）；
  恢复默认只重置导出与限速参数，账号 token 与导出目录保留。

## 列表多选（Shift / Ctrl / 空格）

五个列表（考试列表、我的试卷、试卷库、学情报告、错题本）统一支持：

| 操作 | 效果 |
| --- | --- |
| 单击某行 | 高亮这一行（不改变勾选） |
| **Shift + 单击** | 从上一处高亮处一直高亮到这一行（区域高亮） |
| **Ctrl + 单击** | 追加/去掉一行高亮，可拼出多段选区 |
| **空格** | 把当前**高亮的所有行**一起勾选；若它们已全选，则一起取消 |
| 点复选框列 | 只切换这一行 |
| `全选(当前筛选)` / `全部取消` | 同一个按钮：当前筛选结果全选时显示「全部取消」，否则显示「全选(当前筛选)」 |
| `反选` | 当前可见行里，勾的取消、没勾的勾上 |
| 右上角计数 | `显示 X / 总数 · 已选 Y`，勾选即时刷新 |

- 滚动、切科目、改关键词都**不会丢勾选**（筛选只是把行隐藏，勾选状态还在）。
- 批量导出成功后会自动**清空勾选**（单行「导出」不清空，方便连续点）。

## 重复导出策略（覆盖 / 跳过）

设置页「1 导出位置」里新增「重复导出」：**覆盖**（默认）或 **跳过**。

- 判定单位是**最终产物目录**：考试 = `<…>/<考试名>_<id8>/`；单卷 = `<…>/<试卷名>/`；
  学情报告 = `<…>/<类型>/<日期>/<名称>_<id8>/`；试卷库 = 按 `学科/年级/年份` 分目录后同名 PDF。
- **覆盖**：目录已存在也重新下一遍，同名文件直接覆盖（图片按内容哈希命名，不会重复堆积）。
- **跳过**：目标目录已存在且非空时整份跳过，日志里打「跳过（已存在）：<目录>」，结束汇总写
  `成功 N，跳过 M，共 T`；跳过不重下、不覆盖你手工改过的文件。
- CLI 同样读取配置里的策略（试卷库走 `library` 子命令），命令行输出会汇总跳过条数。

## 导出目录与配置（便携化）

- **配置**：`<程序目录>/config/zhixue_config.json`，随包走；升级时会从旧位置
  （程序目录根下的 `zhixue_config.json`）自动复制迁移一次，原文件保留。
- **默认导出目录**：`<程序目录>/output`，第一次用到时自动创建。
- **浏览器配置目录**：`<程序目录>/<edge|chrome>-profile`（设置页留空即跟随程序目录）；
  升级后第一次运行会把 `~/.zhixue-downloader/<browser>-profile` 整体挪到程序目录，登录态不丢。
- **导出不再弹目录选择框**：点「导出」直接用设置里的目录。
- 想换目录：设置页 →「导出位置」→「浏览…」，**选完立即生效并保存**（不用再点保存设置）；
  也可以直接填路径后点「保存设置」。
- 打包发布时不带 `config/` 和 `output/`：配置里有 token，本机内容不随包分发。

## 图片自动裁掉透明边

智学网的题图/图标常见「整块画布 + 一点点内容」，直接导出会在 Markdown/PDF 里留一大片空白。
下载落盘后会自动按 alpha 通道取内容外接框裁剪（四周留 2px，防抗锯齿被切）：

处理顺序：**先去水印，再裁边**。

- 去水印：把「低 alpha（≤120）+ 中性灰（RGB 通道差 ≤24）+ 中亮度（120–205）」的像素清零，
  也就是那层「科大讯飞」半透明底纹；黑色文字、彩色图形不受影响；
- 去残留：alpha ≤16 的近透明噪点归零，否则外接框会被水印撑满、怎么裁都裁不紧；
- 裁边：按内容外接框裁剪，四周留 2px 防抗锯齿被切；
- 只动画布大小，**像素 1:1 不缩放**，dpi 等元信息保留；
- 仅处理带 alpha 的 PNG/GIF/WebP/BMP；内容已占满 90% 以上的图只去水印不裁；JPG 不处理；
- 日志会写一行「裁图：img_xxx.png 1314x117 → 25x23，去水印 4620 px」。

> 提醒：如果一张图除水印外只有一个小字母（例如答案「C」），裁完就是那个字母本身（25×23 像素）。
> 想要「保留一块画布」的效果，把 `clean_transparent(..., margin=...)` 的留白调大即可。

## 导出目录写不进去（WinError 5）

打包版往「文档」这类受保护目录写文件时，安全软件（火绒的文件/勒索防护）会拦未签名程序，
报 `PermissionError: [WinError 5] 拒绝访问`；源码方式（python.exe）通常不受影响，所以看起来是
「一打包就到处权限错误」。

现在有两层兜底：

1. **导出前选目录**：GUI 每次导出都会弹「选择导出目录」，选完可勾「以后都用这个」；
2. **自动回退**：目标目录真写不进去时，自动改存到 `%LOCALAPPDATA%\zhixue-downloader\导出`，
   并在日志/弹窗里写明原因和实际落地路径（导出不会因此失败）。

要存回「文档」：把程序加入安全软件信任区（火绒「信任区」→ 添加目录）。

## 反爬 / 限速（防封号）

批量下载最容易踩雷的不是登录，而是「刷得太快」。工具内置一层节流，默认参数已经能应付绝大多数情况：

| 机制 | 默认 | 作用 |
| --- | --- | --- |
| 随机间隔 | 0.35 ~ 1.1 秒 | 每个请求前随机等待，请求间隔不再规律 |
| 并发上限 | 2 | 同时最多两个请求在飞（图片下载另有自己的小池子，默认 6 张） |
| 失败退避 | 指数退避，最多 4 次 | 网络抖动、5xx 自动重试，等待时间逐次翻倍 |
| 硬熔断 | — | 遇到 **HTTP 429**、响应里出现「访问过于频繁 / 稍后再试 / 触发风控」、或 **token 失效（3001/3002）** 时，立刻停止**所有**后续请求并提示 |

熔断后不会再偷偷重试：命令行以退出码 `5` 结束（`4` 是普通导出失败），图形界面弹窗写明原因并停在当前任务，避免把账号刷进风控名单。

调整方式：

- 图形界面：`设置 → 请求限速`（间隔 / 并发 / 重试）
- 命令行：`--delay-min 0.8 --delay-max 2.0 --concurrency 1 --retries 2`
- 配置文件：`throttle_min_delay` / `throttle_max_delay` / `throttle_concurrency` / `throttle_retries`

经验值：正常批量导出用默认值即可；一次导出几百份、或刚被限流过，把间隔调到 `0.8 ~ 2.0`、并发降到 `1`。

**同步高效模式**：`sync` 与 GUI「立即同步」默认使用独立的高效限速（不影响考试列表等其他操作的普通限速）：
接口并发 `6`、间隔 `0~0.02` 秒，图片下载并发 `8`、图片线程 `12`。该模式只降低了人为等待与并发限制，
**没有取消**失败退避重试、429/访问频繁/触发风控/token 失效（3001/3002）时的硬熔断；一旦平台返回限流信号，
会立即停止后续请求，不会继续重试刷接口。可在 GUI「数据同步」页签或「设置 → 数据同步」关闭高效模式，
也可调整并发、图片线程与请求间隔；配置文件字段为：
`sync_fast_mode`（默认 `true`）、`sync_fast_min_delay`（默认 `0`）、`sync_fast_max_delay`（默认 `0.02`）、
`sync_fast_concurrency`（默认 `6`）、`sync_fast_image_threads`（默认 `12`）、`sync_fast_image_concurrency`（默认 `8`）。
若提醒被限流或希望更保守，可关闭高效模式或把并发降到 2~4、间隔调到 0.1~0.3 秒。

---

## 登录态怎么来的

三种方式，按推荐顺序：

1. **`login` 子命令 / GUI 的「从 Chrome 自动获取」**（推荐）
   用专用配置目录（默认 `~/.zhixue-downloader/chrome-profile`）开一个带调试端口的浏览器，你在里面登录一次智学网，登录态就持久化在该目录。
   - **复用已有登录态**：之后再跑 `login` 会先无头（不弹窗）读一次 Cookie，几秒内换好 token；只有确实没登录时才弹出窗口。
   - **判登录判的是接口，不是 Cookie**：智学网给未登录访客也会下发一个匿名的 `tlsysSessionId`，所以「Cookie 里有它」不等于登录成功。程序改为轮询 `/container/getCurrentUser`，只有返回真实用户（如 `Sirius / parent`）才继续换 token。
   - **换 token 的接口**：`/container/app/token/getToken`（网页端现行接口，`result` 直接是 JWT 字符串）；老接口 `/middleweb/newToken` 已失效，用它就会报 `code=3002 未登录或登录失效`。
   - *为什么不直接读 Cookie 数据库*：Chrome 运行时独占锁库文件（读取即 `WinError 32`），且新版 Cookie 是 AES-GCM 加密，需要额外解密库。让浏览器自己通过 CDP `Network.getCookies` 交出来最省事，也不用装 `cryptography`。
   - **进程清理**：Windows 上 `terminate()` 只杀浏览器父进程，子进程会继续占着配置目录，导致下次启动「调试端口没有就绪」。程序现在启动前清 `SingletonLock`、结束时用 `taskkill /F /T` 杀整棵进程树。
2. **手动填 token**：GUI 顶部「手动填 Token」，或直接改 `zhixue_config.json` 的 `token` 字段。
3. **老办法**：从浏览器开发者工具里抄 `ui` / `tlsysSessionId`（token 现在也可用网页登录态换）。

**打包版（exe）的特殊情况**：安全软件常把「未签名 exe 创建子进程」整条链路拦掉
（本机火绒实测：从 exe 里起 Chrome 一律以 `0x80000003` 退出，而同一个 `.cmd` 手动双击却正常）。
所以 exe 里点「从 Chrome 自动获取」时**不再尝试自动拉浏览器**，而是：

1. 在 `tmp\` 下生成 `打开登录窗口.cmd`，日志里打印完整路径；
2. 你双击它，在弹出的窗口里登录智学网；
3. 程序轮询 `127.0.0.1:9222` 读 Cookie → 自动换 token 并保存。

> 想恢复「一点就开」：给 exe 做代码签名，或把程序目录加进安全软件白名单。
> 源码方式（`python zhixue_downloader.py login`）不受影响。
> 这也是 `%TEMP%` 不可用时 `tempfile` 报 `No usable temporary directory found` 的同一个根因——
> 程序启动时会把临时目录切到 exe 同级 `tmp\`（`zx/runtime.py`），pandoc/Chrome 子进程跟着受益。

token 是 JWT，`status` 命令会显示到期时间（通常 24 小时）。过期后重跑 `login` 即可。

> `export-exam --id` 既接受完整 `examId`，也接受 `exams` 列表里显示的 8 位前缀（如 `--id 88bd480f`）。

---

## 配置文件

`zhixue_config.json`（放在程序目录或当前目录）：

```json
{
  "uid": "1500000100275953172",
  "tlsysSessionId": "",
  "token": "<JWT>",
  "output_dir": "C:\\Users\\你\\Documents\\智学网导出",
  "formats": ["json", "md"],
  "sync_dir": "C:\\Users\\你\\Documents\\智学网同步",
  "sync_formats": ["json", "md"],
  "math_display": true,
  "tree_dirs": true,
  "download_images": true,
  "image_threads": 6,
  "axToken": "<试卷库 AT，可留空>",
  "axId": "<AX-UI 设备号，可留空>",
  "throttle_min_delay": 0.35,
  "throttle_max_delay": 1.1,
  "throttle_concurrency": 2,
  "throttle_retries": 4,
  "sync_fast_mode": true,
  "sync_fast_min_delay": 0.0,
  "sync_fast_max_delay": 0.02,
  "sync_fast_concurrency": 6,
  "sync_fast_image_threads": 12,
  "sync_fast_image_concurrency": 8,
  "chrome_profile": "",
  "debug_port": 0
}
```

**这个文件里存着登录凭据，不要提交到 git、不要发给别人。**

---

## 运行方式（推荐 bat + 本机 Python）

未签名的 exe 会被安全软件拦「写用户目录 / 起子进程」，表现为到处 `WinError 5`、
浏览器起不来。所以默认改成用本机的 python.exe 跑源码，依赖放在 `vendor/`：

```
zhixue-downloader-v<版本>-portable/
├─ start-gui.bat      双击打开图形界面
├─ start-cli.bat      命令行（start-cli.bat status / login / export-reports …）
├─ install-deps.bat   首次或升级后跑一次（把依赖装进 vendor\）
├─ vendor\            依赖（requests / tqdm / websocket-client / Pillow / pymupdf）
├─ zx\ + zhixue_downloader.py
└─ docs\              使用手册
```

要求：本机有 Python 3.10+（安装时勾「Add python.exe to PATH」）。

**解压后发现缺文件？** 如果 `start-gui.bat` 提示「解压不完整，缺少 zhixue_downloader.py / zx\ …」，
说明解压被中断了（安全软件拦截、解压工具报错、只拖出一部分），压缩包本身是齐的：

1. 换 7-Zip 或 Windows 自带「全部解压缩」，解压到**空文件夹**；
2. 解压前先退出火绒/360 的实时防护，或把解压目录加白；
3. 确认这四样都在：`zhixue_downloader.py`、`zx\`、`vendor\`、`start-gui.bat`。

- 打包：`python build_portable.py` → `dist/zhixue-downloader-v<版本>-portable.zip`
- exe 方式仍保留（`python build_exe.py`），但只建议在没有安全软件拦截的机器上使用；
  PyInstaller 产物会被拦 `%TEMP%` 解包与子进程创建。

## 旧版下载（exe，仅作历史参考）

## 版本 3.1.24（本次发布）

补丁版：只升级随包的 PDF 组件并同步版本与依赖声明，不改变账号、导出或学情报告补全的业务逻辑。

- **升级 PyMuPDF**：随包版本由 1.24.14 升级为 **1.26.7**（MuPDF 1.26.12），使用官方 `cp310-abi3-win_amd64` 轮子，适用于 Python 3.10+；旧版 1.24.x 在 Python 3.14 上因 `typing.ByteString` 被移除而导致 PDF 功能降级的问题不再影响随包版本。
- **依赖声明同步**：`requirements-pdf.txt` 收紧为 `pymupdf>=1.26.7,<1.27`，让源码安装和便携包使用同一 1.26 系列。
- **回归范围**：自动化测试、随包版本核验以及图片版 PDF 生成、合并、横版页码水印和图片压缩冒烟均在本地完成；不涉及真实第三方 OCR / 搜题账号验证。
- **发布形态**：`zhixue-downloader-v3.1.24-portable.zip`（解压后双击 `start-gui.bat`，CLI 用 `start-cli.bat`）。

## 版本 3.1.23

本版把「导出学情报告」扩展为「导出、核对并补全」，并加固了便携包发布边界：

- **学情报告六类两来源**：考试报告与作业报告统一列表、按类型分发；作业支持正确率/得分率、五态作答、知识点、原卷图片和学科权威编码。英语、语文作文的 AI 点评整理为 `composition_tabs` 结构化字段，同时保留可读的 Markdown。
- **作业报告补漏**：补齐英语「年级优秀作文」、英语智批的原卷/标注图，以及语文、物理、化学的题目、答案、解析与知识点；JSON 同时保留结构化字段。平台本来就没有的数据不臆造，仍如实标为缺失。
- **学情报告与错题本同步**：只同步当前账号最近 3 个学年，开始前实际拉取列表并多选学科；按学科显示进度、剩余时间，支持中止与续传、图片跨报告复用。默认高效模式只减少人为等待并提高并发，仍保留限流与风控熔断。
- **阶段 1·独立补丁内核**：平台报告只读，原始值留在 `original`，合并结果写入 `effective` / `provenance`。补丁按字段记录，补缺在平台后续补充后自动让位；显式覆盖绑定原始值哈希，平台变化不会静默盖掉。照片随补丁内嵌并核验哈希；`fill_missing` 补缺、`override` 覆盖两种模式分明。
- **阶段 2·补全工作台与补丁管理**：在界面里体检题目/答案/解析/知识点并人工补录，保存前预览；补丁库独立于导出目录，支持新修订、停用归档/恢复、导入导出便携包，状态区分生效、让位、冲突、孤立、停用与未体检。
- **阶段 3·OCR / 搜题候选辅助**：在「报告体检与补全 → OCR / 搜题服务配置…」中由用户自行配置服务与本机密钥；只有明确点击识别/生成候选时才向所选服务发送照片或文字。候选默认不勾选，必须逐项审核、显式确认后才保存为来源可追溯的 `photo_search` 补丁；第三方模型可能答错，不是平台官方答案。具体服务是否可用、额度和返回质量取决于你的服务商，本版发布前未使用真实服务账号联网验收。
- **打包白名单**：便携包只收录明确列出的运行时代码、依赖与公开手册，不再整目录拷贝仓库；避免把本机同步导出、配置、日志或调查资料带进发布包。
- **发布形态**：推荐 `zhixue-downloader-v3.1.23-portable.zip`（解压后双击 `start-gui.bat`，CLI 用 `start-cli.bat`）；旧的自签名单文件 exe 不再随本版发布。

## 版本 3.1（历史）

在 3.0 基础上加了「学情报告」并把解析缺失做成可读的降级：

- **学情报告批量导出**：新增「学情报告」页签与 `reports` / `export-reports` 子命令，可拉取考试报告与作业报告（近 1/2/3 学年，本账号近 1 学年 300 份）；一份报告 = 成绩概览 + 逐题作答 + 错题明细 + 知识点掌握 + 作答原卷。
- **解析缺失不跳过**：老师未发布解析的卷子照常导出——顶部「解析缺失提示」写明科目与题数，逐题表结构保留、「解析」列逐题标 `解析暂缺`，无题级数据时用题号/题型/难度/得分补占位行；概览与作答原卷不受影响，JSON 带 `analysisMissing` / `missingTopics` / `noMainData`。
- **抓包可诊断**：`mitm_capture.py` 记录 `errors.log`（失败请求/TLS 失败/WS 关闭），`capture_launcher.py` 加 `connection_strategy=lazy` 与崩溃日志，断流时能定位而不是「未知原因」。
- 版本号统一到 3.1；`--version`、GUI 标题、安装器登记同步。

## 版本 3.0

相对上游原版的一次大改版，重点是把「能用」做成「能天天用」：

相对上游原版的一次大改版，重点是把「能用」做成「能天天用」：

- **图形界面**：考试列表 / 我的试卷 / 试卷库(全国) / 错题本 / 设置 五页签；七维筛选、跨筛选勾选、行内「导出」、高 DPI 适配。
- **试卷库(全国)**：对接 App 移动端接口，多学科 × 多地区 × 多年份批量下载，`--list-only` 先看清单；AT/AX-UI 可从抓包目录一键提取。
- **四种导出格式**：JSON / Markdown / Word / PDF 任意勾选，图片落本地并相对引用。
- **排版版 PDF**：文字与图片混排，答题卡扫描页按 A4 横版满页铺满并叠页码；整场考试产出合订本 `exam.pdf`。
- **公式可靠性**：修复「一条公式被拆成多个 span → `$a$$b$`」与「句中 `$$` 导致 Typora 显示源码」两类问题；整行复杂公式才升 `$$…$$`。
- **CLI 与 GUI 完全对齐**：同一套筛选维度与导出链路；列表命令支持 `--json` / `--json-raw`，可 `|` 给 `export-* --ids-from -`。
- **限速与熔断**：随机间隔 + 并发上限 + 退避重试；遇 429 / token 失效整体停止（`RiskStop`），不会把账号刷进风控。
- **发布形态**：`zhixue-cli.exe` / `zhixue-gui.exe` 两个单文件（Python 与 PyMuPDF 已打包；pandoc / Chrome 为外部依赖，缺失时自动降级）。

---

## 原版功能对照

保留的行为：题库作业/自由出题/习惯练习三类作业的题目、答案、提交解析；题目高清图替换；过期作业的答案下载；提交无法预览时仍可下载；同名文件自动加序号；批量重命名为连续编号；双线程「边问路径边下载」。

修复/增强：

- 获取 token 的旧接口 `/middleweb/newToken` 现需网页登录态，已改走 Chrome 自动获取。
- `checkToken` 的成功判定（成功时 `result` 为空字符串，旧代码会误判失败）。
- 接口返回的 `imageAnswer` 是 JSON 字符串，旧版会把它整串塞进 `![]()`，现已展开。
- 公式图（`data-latex`）自动还原成 LaTeX（`$y=\mathrm{e}^x+x$`），不再变成一堆小图片。

---

## 自签名 exe（可选，不解决火绒拦截）

`probe/sign_self.ps1` 用 PowerShell 生成自签名代码签名证书并给 onedir 里的两个 exe 签名：

```powershell
powershell -ExecutionPolicy Bypass -File probe\sign_self.ps1
# 证书/私钥输出到 sign\zhixue-selfsigned.pfx|cer（已 gitignore）
signtool verify /pa /v dist_onedir\zhixue-cli\zhixue-cli.exe
```

**实测结论（2026-12-11，本机火绒）**：签名成功、`Get-AuthenticodeSignature` 为 `Valid`，
但**依然拦**——签名后从 exe 里 Popen Chrome 还是 `rc=2147483651 (0x80000003)`。
火绒按「进程行为 + 信任区」判定，不认自签名证书（未在它的信任库/无信誉）。
自签名也不消除别人机器上的 SmartScreen（那需要 OV/EV 证书 + 下载信誉积累）。

它真正的作用：UAC 里显示发布者名称而非「未知发布者」、属性页能看到签名、
部分 EDR 对「有效签名」放宽策略、以及作为「按证书加白」的前提（火绒信任区里可加证书）。

**想让打包版恢复「一键弹浏览器」**，只有：① 把 exe 加进火绒信任区；② 买代码签名证书；
③ 继续用现在的「生成 `打开登录窗口.cmd` 让用户双击」方案（v3.1.2 已默认走这条）。

## 学情报告：按类型适配（v3.1.23）

「学情报告」在 App 里是**两个 tab、两套接口、六种详情布局**，不是一套数据：

| 来源 | 类型标签 | 判据 | 指标 | 详情接口 |
| --- | --- | --- | --- | --- |
| 考试报告 | 手阅作业 / 限时作业 / 周考 / 月考 | `examType` | 我的得分率 | `report/exam/*`（网页 token 即可） |
| 作业报告 | 智批作业 / 手阅作业(纸笔) / 写作 / 作文 | `hwQueryType` | 得分率 或 **正确率**（`scoreMode`） | `gece…/platform/wow/getHomeworkReport*`（**需 App token**） |

- GUI/CLI 的学情报告列表现在**合并两个来源**，`类型` 列显示细分标签，`new` 前缀对应 `newFlag`；
- 导出按来源分发：作业报告走 `zx/homework_report.py`（正确率/得分率、提交时间、知识点、五态答题、原卷），考试报告走原链路；
- 作业详情的「正确率、提交时间、五态、知识点」需要 App token：抓一次包后执行
  `zhixue-cli.exe harvest-app-token`（自动挑最新未过期的写入 `config/zhixue_config.json` 的 `app_token`）；
- 完整对照表（字段/布局/差异）见 [docs/学情报告-类型对照.md](docs/学情报告-类型对照.md)。

## 已知限制

- 只有智学网「学生端」能看到的数据：没发布学情报告的卷、没有错题的卷，导出时会明确提示「错题本无数据」。
- 图片全部来自智学网 CDN，个别签名 URL 会过期；导出时若某张图 403，会记进 `paper.json` 的 `failedImages`。
- 未登录 / token 过期时所有命令会直接提示去 `login`，不会静默失败。
- 图形界面的「从 Chrome 自动获取」依赖本机浏览器；在无桌面的服务器上请用 `login` + 手动 token。
- 图形界面若整体发虚，说明进程没拿到 DPI 感知（极少数被外部启动器注入 `__COMPAT_LAYER` 的情况）；直接在 cmd/PowerShell 里跑 `python zhixue_downloader.py --gui` 即可。
- 试卷库/错题本的下拉框在「加载全部试卷」之后才有内容——选项是从已加载的试卷里统计出来的。
- 导出的 Markdown 里，`$$…$$` 必须是**独占一行**才会被 Typora/VSCode 识别；工具已保证这一点，手工编辑时别把 `$$` 写进句子中间。
- 单文件 exe 启动要解压到 `%TEMP%`；系统临时目录不可写时会报 `Could not create temporary directory!`，把 `TMP`/`TEMP` 指到可写目录即可。
- 智学网**网页端没有试卷库入口**；「试卷库(全国)」走的是 App 的移动端接口，需要 AT / AX-UI（约 10 天过期，重新抓包即可）。
- 公式里的 `\text{}`、`\overrightarrow{}`、`\begin{cases}` 等宏，Typora 自带 KaTeX 不全部支持；报「Undefined control sequence」时是**阅读器**的限制，md 内容本身是合法 LaTeX（导出 PDF/Word 走 Chrome/Word 排版，不受此影响）。

---

## 附：抓 App「试卷库」接口（抓包）

网页端没有试卷库，App 的题库走移动端专有接口。想把它接进来，得先抓到手机上的请求。

### 方案 A：mitmproxy（推荐，已配好脚本）

```bat
:: 双击 probe\run_capture.cmd 即可；等价命令：
python probe\capture_launcher.py

:: 只看诊断和步骤、不起代理（排查连不上时用）
python probe\capture_launcher.py --dry-run

:: Android 走 USB，绕开 Wi-Fi 和防火墙
python probe\capture_launcher.py --adb
```

启动器会打印本机 IP、标注哪个是手机该填的、并自检防火墙。**手机连不上 90% 是 Windows 防火墙**：Wi-Fi 被识别成「公用网络」时默认禁止入站，在管理员 PowerShell 里放行一次即可：

```powershell
New-NetFirewallRule -DisplayName "zx-capture-8080" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow -Profile Any
# 或者把 Wi-Fi 改成专用网络（首次监听时会弹「允许访问」）
Set-NetConnectionProfile -InterfaceAlias WLAN -NetworkCategory Private
```

验证连通性：手机浏览器打开 `http://<电脑IP>:8080`，能看到 mitmproxy 的报错页就说明通了（不是 `http://mitm.it`）。

1. 手机与电脑连同一个 Wi-Fi，手机 HTTP 代理设成「电脑 IP:8080」（`ipconfig` 看 IPv4）。
2. 手机浏览器打开 `http://mitm.it` 装证书：Android 装「user 证书」够先用；iOS 装完还要去「设置 → 通用 → 关于本机 → 证书信任设置」打开完全信任。
3. 打开智学网 App → 试卷库：**年级、学科、年份、地区每个筛选条件各点一次**，往下翻两页，再点开一份试卷。
4. 电脑上 Ctrl+C 结束，结果在 `probe/cap/<时间戳>/`：`index.jsonl` + `flows/*.json`（每条请求一个文件，JSON 已格式化）。
5. `python probe/cap_report.py probe/cap/<时间戳> --show-keys` 会按「像不像试卷库接口」打分排序，并把返回结构摊开。

插件只留域名含 `zhixue` 的请求、跳过静态资源；`--set keep_auth=false` 可把 Cookie/XToken 打码（默认保留，方便我直接回放验证）。

#### 抓一半就「连接中断」怎么定位

老版本只记录成功的 flow，代理中途异常退出时**什么都没留下**，只能干瞪眼。现在加了三样东西：

| 文件 | 内容 |
| --- | --- |
| `probe/cap/<时间戳>/errors.log` | 传输层失败逐条记录：`FLOW ERROR … -> ConnectionResetError`、`TLS FAILED (client/server) …`、`WEBSOCKET END …` |
| `probe/cap/crash-<时间戳>.log` | 代理进程如果抛未捕获异常退出，完整 traceback 落在这里（控制台也会提示路径） |
| `index.jsonl` | 仍是每条成功请求一行；失败请求只进 errors.log，不污染索引 |

另外启动器固定加了 `--set connection_strategy=lazy`：**先把客户端请求收完再连上游**，App 频繁开新连接又立刻掐断时不会连带炸掉代理（老版本 eager 模式最容易在这里「连接中断」）。
真出问题时，把 `crash-*.log` + 同一时间戳目录里的 `errors.log` 一起发出来，就能直接看出是客户端掐断、上游拒绝还是证书问题。

已知的固定行为：**AI 错题分析（`/api-parentErrorBook/.../step/analysis`）是流式的**，App 分析完就关连接，日志里出现一条 `FLOW ERROR` 属正常，不影响其他 flow 落盘。

### 方案 B：HAR（不想装代理）

Chrome/Edge F12 → Network → 操作一遍 → 右键「Save all as HAR with content」；或者手机上用 HttpCanary / Stream 直接导出 `.har`：

```bash
python probe/har_extract.py capture.har -o probe/cap/har
python probe/cap_report.py probe/cap/har --show-keys
```

### App 绕过系统代理时（已确认智学网会绕过）

2026-12-09 实测：智学网 App 的原生接口（`www.zhixue.com` / `app.zhixue.com`）**不走系统代理**，
代理模式下只能看到它的日志上报（`log.zhixue.com:9120`）。两种办法：

**办法 1：WireGuard 模式（能直接看到 HTTPS 明文）**

```bash
python probe\capture_launcher.py --wg
# 或 .\probe\run_capture.cmd --wg
```

首次要放行 UDP 入站（管理员 PowerShell 执行一次）：

```powershell
New-NetFirewallRule -DisplayName "zx-capture-wg" -Direction Inbound -Protocol UDP -LocalPort 51820 -Action Allow -Profile Any
```

然后手机装 WireGuard → + → 扫终端里的二维码 → 连上；**手机 Wi-Fi 代理要关掉**（VPN 已经接管流量）。

**办法 2：不用解密 HTTPS，读 App 自己的登录日志（最省事）**

App 会把每个网络请求的 URL 明文写进运行日志，再用 HTTP 上报到
`log.zhixue.com:9120/httpLog/appRunLog/batchCreate`（这条路走系统代理，不需要证书）。
开着代理模式在 App 里点一遍试卷库，等 1～2 分钟让它批量上报，然后：

```bash
python probe/log_urls.py probe/cap/<抓包目录>
```

会列出 App 真实调过的全部接口，并把 App 的 JWT 存到 `app_token.txt`。App 的 token 与网页
`XToken` 不通用（JWT 里 `uid` 是 40 位 hex，有效期约 24 小时），可以拿它直接试接口：

```bash
python probe/app_api_probe.py --cap probe/cap/<抓包目录>
```

### 抓不到时的排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| App 里网络全部失败 | 代理没生效 / 不在同一网段 | 手机浏览器先开 `http://mitm.it` 验证能通 |
| 只有 App 连不上，浏览器正常 | App 校验证书（certificate pinning） | 关掉 App 的「安全网络」开关；或用 Android 7 以下/模拟器；或 root + frida 关掉 pinning |
| 抓到一堆但全是 `static.zhixue.com` 的 js | 试卷库走的是 WebView 的 H5 | 用 `chrome://inspect` 连手机 WebView，直接看 XHR，再按方案 B 导出 HAR |

抓到之后把目录发我，我按它的入参/返回把「全国试卷库」接成新的数据源（筛选维度、分页、图片与答案字段都能对上）。

## 依赖与 Python 版本（2026-12-12 补）

| 情况 | 现象 | 处理 |
| --- | --- | --- |
| Python 3.14 + 旧 vendor | `import requests` 直接崩（退出码 `-1073741819` / `0xC0000005`），主程序无任何输出 | 启动脚本会**自动删掉** `vendor\charset_normalizer\*.pyd` 后重试；仍不行就装 3.12/3.13 |
| PyMuPDF 1.24.x + Python 3.14 | `AttributeError: module 'typing' has no attribute 'ByteString'`（PDF 降级为图片版） | 便携包 v3.1.24 已内置 PyMuPDF 1.26.7；源码安装由 `requirements-pdf.txt` 要求 `pymupdf>=1.26.7,<1.27`，跑一次 `install-deps.bat` 升级 |
| 想最稳 | — | 用 Python **3.12 或 3.13**，依赖全有现成轮子 |

`install-deps.bat` 现在会：装依赖 → 删除 charset_normalizer 的编译扩展（强制纯 Python）→ `import requests, PIL, tqdm, websocket` 验证，失败会打印处理建议。

### 换 Python 版本时注意（2026-12-12）

- `vendor\` 里的二进制是按**某个 Python 小版本**编译的（如 `cp314`），换解释器后必须重跑一次 `install-deps.bat` 让它重装对应轮子。
- Windows 的 `py -3` 默认选**已安装的最高版本**：装了 3.14 再装 3.13，`py -3` 仍然走 3.14。
  本工具的启动脚本已改为优先 `py -3.13` → `py -3.12` → `py -3`；手工跑命令时请显式写 `py -3.13`。
- 想彻底避免歧义：卸载 3.14，或设用户环境变量 `PY_PYTHON=3.13`。

### 3.1.21（2026-12-12）学年窗口修复

- **新学年数据查不到**：`report.list_reports` 学年窗口少算一年（`now.year - index - 1` 起算），
  当前学年被整段跳过，2026-09 之后的数据全部缺失。改为 `zx/schoolyear.py` 统一按 8/1 切学年。
- `api.academic_years()` 按学年代码倒序，并在服务端缺当前学年时补一条，避免 `exams()[:3]` 拿到旧学年。
- 新增 CLI `years`：打印每个学年窗口的起止与考试条数、最近学年报告数，排查「某段时间没数据」时先跑它。

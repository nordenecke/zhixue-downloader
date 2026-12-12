"""学情报告（考试报告 / 作业报告）：抓取 + Markdown/JSON 导出。

数据源与手机 App 一致，全部是明文接口：

- 列表：``ali-bg.zhixue.com/api-parentReport/report/getPageAllExamList``
- 试卷清单：``…/report/exam/getReportMain``
- 逐题作答：``…/report/paper/getPaperAnalysis``（返回的是 JSON 字符串）
- 知识点掌握：``…/report/paper/getKnowledgeHoldInfo``
- 答题卡原图：``…/report/paper/getCheckSheet``（``sheetImages`` 为带签名的 OSS 链接）

这些接口只认网页登录态里的 ``token``，无需 App 抓包。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import requests

from . import http
from requests.packages.urllib3.exceptions import InsecureRequestWarning

requests.packages.urllib3.disable_warnings(InsecureRequestWarning)

from . import formats as fmt
from .paths import resolve_root
from .api import AuthError, ZhixueError
from .export import ImageDownloader, ExportOptions, _as_url_list, safe_name
from .htmlmd import html_to_markdown, text_only
from .schoolyear import recent_bounds
from .throttle import RiskStop, Throttle

BASE = "https://ali-bg.zhixue.com/api-parentReport/report"
CST = timezone(timedelta(hours=8))

REPORT_TYPES = {"exam": "考试报告", "homework": "作业报告"}
TYPE_LABELS = {
    "exam": "考试",
    "homework": "作业",
    "limitedTimeWork": "限时作业",
    "terminalExam": "期末",
    "monthlyExam": "月考",
    "weeklyExam": "周测",
    "midtermExam": "期中",
}

_IMG_SRC = re.compile(r'<img[^>]+src="([^"]+)"', re.I)


class ReportError(ZhixueError):
    """报告接口返回错误。"""


def ms_date(value: Any) -> str:
    try:
        ms = int(value)
    except (TypeError, ValueError):
        return ""
    return datetime.fromtimestamp(ms / 1000, CST).strftime("%Y-%m-%d")


def type_label(code: str) -> str:
    return TYPE_LABELS.get(str(code or ""), str(code or ""))


def _normalize_ws(text: str, limit: int = 0) -> str:
    text = re.sub(r"\s+", " ", (text or "").replace("|", "\\|")).strip()
    if limit and len(text) > limit:
        return text[: limit - 1] + "…"
    return text


@dataclass
class ReportClient:
    """报告接口客户端：一个 token 够用。"""

    token: str
    throttle: Optional[Throttle] = None
    timeout: float = 30.0
    session: requests.Session = field(default_factory=http.new_session, repr=False)

    def __post_init__(self) -> None:
        self.throttle = self.throttle or Throttle()
        self.session.trust_env = False
        self.session.headers.update(
            {
                "Origin": "https://www.zhixue.com",
                "Referer": "https://www.zhixue.com/",
                "Accept": "application/json, text/plain, */*",
                "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15",
            }
        )

    # ------------------------------------------------------------ HTTP
    def call(self, path: str, **params: Any) -> Any:
        params["token"] = self.token
        url = BASE + path

        def once() -> Any:
            resp = self.session.get(url, params=params, timeout=self.timeout)
            if resp.status_code == 429:
                raise RiskStop("报告接口返回 429，已停止")
            if resp.status_code >= 500:
                raise ReportError(f"报告接口 {resp.status_code}")
            try:
                data = resp.json()
            except ValueError as exc:  # noqa: TRY003
                raise ReportError(f"报告接口返回非 JSON：{resp.text[:80]}") from exc
            code = data.get("errorCode")
            if code in (3001, 3002, 3003):
                self.throttle.trip(f"登录态失效（{code}）：请重新获取 token", kind="auth")
                raise AuthError(f"登录态失效（{code}），请重新获取 token")
            if code not in (0, None):
                raise ReportError(f"{data.get('errorInfo') or '报告接口错误'}（{code}）")
            return data.get("result")

        return self.throttle.call(once)

    # ------------------------------------------------------------ 查询
    def list_reports(
        self,
        report_type: str = "exam",
        years: int = 3,
        keyword: str = "",
        subject: str = "",
        limit: int = 0,
    ) -> List[Dict[str, Any]]:
        """按学年拉报告列表（``report_type`` 取 exam / homework）。"""
        items: List[Dict[str, Any]] = []
        seen: set = set()
        page = 1
        for start, end in recent_bounds(years):
            page = 1
            while page <= 30:
                result = self.call(
                    "/getPageAllExamList",
                    pageIndex=page,
                    pageSize=20,
                    startSchoolYear=start,
                    endSchoolYear=end,
                    reportType=report_type,
                    actualPosition=0,
                ) or {}
                batch = result.get("examInfoList") or []
                for exam in batch:
                    key = str(exam.get("examId") or "")
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    exam["_reportType"] = report_type
                    items.append(exam)
                    if limit and len(items) >= limit:
                        return self._filter(items, keyword, subject)
                if not result.get("hasNextPage") or not batch:
                    break
                page += 1
        return self._filter(items, keyword, subject)

    @staticmethod
    def _filter(items: List[Dict[str, Any]], keyword: str, subject: str) -> List[Dict[str, Any]]:
        out = items
        if keyword:
            out = [x for x in out if keyword in str(x.get("examName") or "")]
        if subject:
            out = [x for x in out if subject in str(x.get("examName") or "")]
        out.sort(key=lambda x: x.get("examCreateDateTime") or 0, reverse=True)
        return out

    def papers(self, exam_id: str) -> Dict[str, Any]:
        return self.call("/exam/getReportMain", examId=exam_id) or {}

    def topics(self, exam_id: str, paper_id: str) -> List[Dict[str, Any]]:
        raw = self.call("/paper/getPaperAnalysis", paperId=paper_id, examId=exam_id)
        if isinstance(raw, str):
            raw = json.loads(raw) if raw.strip() else {}
        topics: List[Dict[str, Any]] = []
        for group in (raw or {}).get("typeTopicAnalysis") or []:
            for dto in group.get("topicAnalysisDTOs") or []:
                topics.append(dto)
        topics.sort(key=lambda x: x.get("topicNumber") or 0)
        return topics

    def answer_info(self, exam_id: str, paper_id: str) -> Dict[int, Dict[str, Any]]:
        """getAnswerInfo：题号 → 题型/难度/年级均分（比 topicType 码可靠）。"""
        data = self.call("/paper/getAnswerInfo", paperId=paper_id, examId=exam_id) or {}
        out: Dict[int, Dict[str, Any]] = {}
        for item in data.get("answerInfoDTOList") or []:
            try:
                out[int(item.get("topicNumber"))] = item
            except (TypeError, ValueError):
                continue
        return out

    def knowledge(self, exam_id: str, paper_id: str) -> Dict[str, Any]:
        return self.call("/paper/getKnowledgeHoldInfo", paperId=paper_id, examId=exam_id) or {}

    def sheets(self, exam_id: str, paper_id: str) -> List[str]:
        data = self.call("/paper/getCheckSheet", paperId=paper_id, examId=exam_id) or {}
        return _as_url_list(data.get("sheetImages"))


# ---------------------------------------------------------------- 组装
def build_report(
    client: ReportClient,
    exam: Dict[str, Any],
    *,
    with_topics: bool = True,
    with_sheets: bool = True,
    log: Callable[[str], None] = lambda *_: None,
) -> Dict[str, Any]:
    """把一场考试/作业的报告抓成一个大字典。"""
    exam_id = str(exam.get("examId") or "")
    try:
        main = client.papers(exam_id) or {}
    except (ZhixueError, ReportError) as exc:
        # 作业类报告经常没有 getReportMain（老师没发布），不能因此放弃整份报告
        log(f"  报告主数据获取失败（按无解析处理）：{exc}")
        main = {}
    paper_list = list(main.get("paperList") or [])
    if not paper_list:
        paper_list = [
            {
                "paperId": "",
                "subjectName": "",
                "paperName": exam.get("examName") or "",
                "userScore": exam.get("score"),
                "standardScore": exam.get("standardTotalScore"),
                "scoreRate": None,
                "clazzRank": None,
                "gradeRank": None,
                "showKnowledge": False,
                "_noMain": True,
            }
        ]
    papers: List[Dict[str, Any]] = []
    for paper in paper_list:
        paper_id = str(paper.get("paperId") or "")
        item: Dict[str, Any] = {
            "paperId": paper_id,
            "subjectCode": paper.get("subjectCode") or "",
            "subjectName": paper.get("subjectName") or paper.get("title") or "",
            "paperName": paper.get("paperName") or "",
            "userScore": paper.get("userScore"),
            "standardScore": paper.get("standardScore"),
            "scoreRate": paper.get("scoreRate"),
            "clazzRank": paper.get("clazzRank"),
            "gradeRank": paper.get("gradeRank"),
            "showKnowledge": bool(paper.get("showKnowledge")),
            "topics": [],
            "answerInfo": {},
            "knowledge": {},
            "sheets": [],
            "analysisMissing": bool(paper.get("_noMain")),
            "missingTopics": 0,
            "noMainData": bool(paper.get("_noMain")),
        }
        if with_topics and paper_id:
            try:
                item["topics"] = client.topics(exam_id, paper_id)
            except ZhixueError as exc:
                log(f"  题目作答获取失败：{exc}")
            try:
                extra = client.answer_info(exam_id, paper_id)
            except ZhixueError as exc:
                extra = {}
                log(f"  题型信息获取失败：{exc}")
            item["answerInfo"] = extra
            for topic in item["topics"]:
                more = extra.get(int(topic.get("topicNumber") or 0) or -1) or {}
                if more:
                    topic["sectionName"] = more.get("sectionName") or ""
                    topic["difficult"] = more.get("difficult") or ""
                    topic["gradeAvgScore"] = more.get("gradeAvgScore")
            # 解析是否缺失：「题干/答案/解析」全靠 getPaperAnalysis，拿不到就是平台没发布
            lacking = [
                topic
                for topic in item["topics"]
                if not str(topic.get("analysisHtml") or "").strip()
                and not str(topic.get("topicAnalysisImgUrl") or "").strip()
            ]
            item["missingTopics"] = len(lacking) if item["topics"] else len(extra)
            item["analysisMissing"] = not item["topics"] or bool(lacking)
            if item["showKnowledge"]:
                try:
                    item["knowledge"] = client.knowledge(exam_id, paper_id)
                except ZhixueError as exc:
                    log(f"  知识点获取失败：{exc}")
        if with_sheets and paper_id:
            try:
                item["sheets"] = client.sheets(exam_id, paper_id)
            except ZhixueError as exc:
                log(f"  答题卡获取失败：{exc}")
        papers.append(item)
    return {
        "examId": exam_id,
        "examName": exam.get("examName") or "",
        "examType": exam.get("examType") or "",
        "examTypeName": exam.get("examTypeName") or type_label(exam.get("examType")),
        "date": ms_date(exam.get("examCreateDateTime")),
        "dateMs": exam.get("examCreateDateTime"),
        "score": exam.get("score"),
        "standardTotalScore": exam.get("standardTotalScore"),
        "reportType": exam.get("_reportType") or "exam",
        "papers": papers,
        "fetchedAt": datetime.now(CST).isoformat(timespec="seconds"),
    }


# ---------------------------------------------------------------- 渲染
def _answer_md(value: Any) -> str:
    """我的答案/正确答案：纯文本或图片链接。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith("http"):
        return f"![]({text})"
    return f"`{text}`" if len(text) <= 24 else text


def render_markdown(report: Dict[str, Any]) -> Tuple[str, List[str]]:
    """返回 (Markdown, 图片 URL 列表)。"""
    images: List[str] = []
    lines: List[str] = []
    name = report.get("examName") or "学情报告"

    lines.append(f"# {name}")
    lines.append("")
    meta = [
        f"- 类型：{report.get('examTypeName') or type_label(report.get('examType'))}",
        f"- 日期：{report.get('date') or '—'}",
    ]
    if report.get("score") not in (None, "", 0):
        meta.append(f"- 总分：{report.get('score')} / {report.get('standardTotalScore') or '—'}")
    lines.extend(meta)
    lines.append("")

    # 解析缺失汇总（放在最显眼的位置）
    missing_papers = [p for p in (report.get("papers") or []) if p.get("analysisMissing")]
    if missing_papers:
        total_missing = sum(int(p.get("missingTopics") or 0) for p in missing_papers)
        names = [p.get("subjectName") for p in missing_papers if p.get("subjectName")]
        subjects = "、".join(names) if names else "本报告"
        scope = f"共 {total_missing} 道题" if total_missing else "整卷"
        lines.extend(
            [
                f"> ⚠ **解析缺失提示**：{subjects}{'，' if scope.startswith('共') else ''}{scope}"
                "未获取到题目解析（平台未发布）。",
                "> 逐题表结构完整保留，缺失处逐题标注「解析暂缺」；成绩概览与作答原卷照常导出，"
                "需要时可按作答原卷补充。",
                "",
            ]
        )

    # 概览
    lines.append("## 成绩概览")
    lines.append("")
    lines.append("| 科目 | 得分 | 满分 | 得分率 | 班级排名 | 年级排名 |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
    for paper in report.get("papers") or []:
        rate = paper.get("scoreRate")
        rate_text = f"{float(rate) * 100:.1f}%" if isinstance(rate, (int, float)) else "—"
        lines.append(
            "| {} | {} | {} | {} | {} | {} |".format(
                paper.get("subjectName") or "（平台未提供）",
                "—" if paper.get("noMainData") else _num(paper.get("userScore")),
                "—" if paper.get("noMainData") else _num(paper.get("standardScore")),
                rate_text,
                paper.get("clazzRank") if paper.get("clazzRank") not in (None, 0) else "—",
                paper.get("gradeRank") if paper.get("gradeRank") not in (None, 0) else "—",
            )
        )
    lines.append("")

    for paper in report.get("papers") or []:
        subject = paper.get("subjectName") or paper.get("paperName") or "逐题明细"
        lines.append(f"## {subject}")
        lines.append("")

        topics = paper.get("topics") or []
        answer_info = paper.get("answerInfo") or {}
        if topics or answer_info or paper.get("noMainData"):
            if topics and paper.get("missingTopics"):
                lines.extend([
                    f"> ⚠ **解析缺失 {paper.get('missingTopics')} 题**："
                    "平台未发布这些题的题干/答案/解析，逐题表与明细已保留位置并标注「解析暂缺」，"
                    "概览与作答原卷不受影响。",
                    "",
                ])
            lines.append("### 题目作答")
            lines.append("")
            lines.append(
                "| 题号 | 题型 | 难度 | 得分/满分 | 年级均分 | 我的答案 | 正确答案 | 知识点 | 解析 |"
            )
            lines.append("| --- | --- | --- | ---: | ---: | --- | --- | --- | --- |")
            if topics:
                for topic in topics:
                    kn = ", ".join(
                        k.get("name") or ""
                        for group in (topic.get("relatedKnowledgeGroups") or [])
                        for k in (group.get("relatedKnowledges") or [])[:2]
                    )
                    has_analysis = _has_analysis(topic)
                    lines.append(
                        "| {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
                            topic.get("topicNumber") or "—",
                            _normalize_ws(str(topic.get("sectionName") or ""), 10) or "—",
                            topic.get("difficult") or _difficulty(topic.get("difficultyValue")),
                            f"{_num(topic.get('score'))} / {_num(topic.get('standardScore'))}",
                            _num(topic.get("gradeAvgScore")) if topic.get("gradeAvgScore") is not None else "—",
                            _cell_answer(topic.get("userAnswer"), images),
                            _cell_answer(topic.get("standardAnswer"), images),
                            _normalize_ws(kn, 30) or "—",
                            "✓" if has_analysis else "解析暂缺",
                        )
                    )
            else:
                if not answer_info:
                    lines.append(
                        "| — | — | — | — | — | — | — | — | 解析暂缺 |"
                    )
                for number in sorted(answer_info):
                    more = answer_info[number] or {}
                    lines.append(
                        "| {} | {} | {} | {} / {} | {} | — | — | — | 解析暂缺 |".format(
                            number,
                            _normalize_ws(str(more.get("sectionName") or ""), 10)
                            or str(more.get("sectionCode") or "—"),
                            _difficulty(more.get("difficult")),
                            _num(more.get("score")),
                            _num(more.get("standardScore")),
                            _num(more.get("gradeAvgScore"))
                            if more.get("gradeAvgScore") is not None
                            else "—",
                        )
                    )
            lines.append("")

            wrong = [t for t in topics if not t.get("isCorrect") and _num(t.get("score")) != _num(t.get("standardScore"))]
            if wrong:
                lines.append("### 错题明细")
                lines.append("")
                if paper.get("missingTopics"):
                    lines.append(
                        f"> ⚠ 本卷有 {paper.get('missingTopics')} 道题**解析暂缺**（平台未发布），已在下方逐题标注。"
                    )
                    lines.append("")
                for topic in wrong:
                    lines.extend(_topic_block(topic, images))
                    lines.append("")
            elif not topics:
                lines.extend(
                    [
                        "### 错题明细",
                        "",
                        "> ⚠ **解析暂缺**：平台未发布本卷的题干与解析，无法列出错题详情；"
                        "逐题得分见上表，可对照「作答原卷」自行补充。",
                        "",
                    ]
                )

        knowledge = paper.get("knowledge") or {}
        if knowledge:
            rows = []
            for key, label in (("weakKnowledgeInfoList", "薄弱"), ("improvedKnowledgeInfoList", "待提升"), ("graspKnowledgeInfoList", "已掌握")):
                for k in knowledge.get(key) or []:
                    rows.append((label, k))
            if rows:
                lines.append("### 知识点掌握")
                lines.append("")
                lines.append("| 状态 | 知识点 | 得分率 | 错题数 |")
                lines.append("| --- | --- | ---: | ---: |")
                for label, k in rows:
                    rate = k.get("rate")
                    lines.append(
                        "| {} | {} | {} | {} |".format(
                            label,
                            _normalize_ws(str(k.get("knowledgeName") or ""), 60),
                            f"{float(rate) * 100:.0f}%" if isinstance(rate, (int, float)) else "—",
                            k.get("errorTopicCount") or 0,
                        )
                    )
                lines.append("")

        sheets = paper.get("sheets") or []
        if sheets:
            lines.append("### 作答原卷")
            lines.append("")
            for index, url in enumerate(sheets, start=1):
                lines.append(f"第 {index} 页")
                lines.append("")
                lines.append(f"![]({url})")
                lines.append("")
                images.append(url)

    md = "\n".join(lines).rstrip() + "\n"
    return md, images


def _num(value: Any) -> str:
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return f"{value:g}"
    return str(value or "—")


def _difficulty(value: Any, fallback: Any = "") -> str:
    mapping = {1: "易", 2: "中", 3: "难"}
    if isinstance(value, (int, float)):
        return mapping.get(int(value), str(value))
    return str(fallback or "—")


def _cell_answer(value: Any, images: List[str]) -> str:
    text = str(value or "").strip()
    if not text:
        return "—"
    if text.startswith("http"):
        images.append(text)
        return "![](" + text + ")"
    return _normalize_ws(text, 18)


def _topic_block(topic: Dict[str, Any], images: List[str]) -> List[str]:
    number = topic.get("topicNumber") or topic.get("disTitleNumber") or ""
    out = [f"#### 第 {number} 题（{_num(topic.get('score'))} / {_num(topic.get('standardScore'))} 分）", ""]
    content = html_to_markdown(topic.get("contentHtml") or "", collect_images=images)
    if content.strip():
        out.extend([content.strip(), ""])
    if topic.get("topicImgUrl"):
        images.append(topic["topicImgUrl"])
        out.extend([f"![]({topic['topicImgUrl']})", ""])
    my = _answer_md(topic.get("userAnswer"))
    if my:
        out.extend([f"**我的答案**：{my}", ""])
    right = _answer_md(topic.get("standardAnswer"))
    if right:
        out.extend([f"**正确答案**：{right}", ""])
    analysis = html_to_markdown(topic.get("analysisHtml") or "", collect_images=images)
    if analysis.strip():
        out.extend(["**解析**", "", analysis.strip(), ""])
    if topic.get("topicAnalysisImgUrl"):
        images.append(topic["topicAnalysisImgUrl"])
        out.extend([f"![]({topic['topicAnalysisImgUrl']})", ""])
    if not _has_analysis(topic):
        out.extend(["> ⚠ **解析暂缺**：平台未发布本题解析，需用户补充。", ""])
    return out


def _has_analysis(topic: Dict[str, Any]) -> bool:
    """是否拿到了题干/答案/解析（`getPaperAnalysis` 有数据）。"""
    return bool(
        str(topic.get("analysisHtml") or "").strip()
        or str(topic.get("topicAnalysisImgUrl") or "").strip()
    )


# ---------------------------------------------------------------- 导出
@dataclass
class ReportResult:
    name: str
    folder: Path
    files: List[Path] = field(default_factory=list)
    images: int = 0
    error: str = ""


def export_report(
    report: Dict[str, Any],
    root: Path,
    options: ExportOptions,
    *,
    log: Callable[[str], None] = lambda *_: None,
) -> ReportResult:
    """把一份报告写盘：``<root>/<类型>/<日期>/<考试名>/``。"""
    root, note = resolve_root(Path(root))
    if note:
        log(note.splitlines()[0])
    kind = "作业报告" if report.get("reportType") == "homework" else "考试报告"
    folder = root / kind / (report.get("date") or "未知日期") / safe_name(
        f"{report.get('examName') or '学情报告'}_{str(report.get('examId'))[:8]}", 100
    )
    folder.mkdir(parents=True, exist_ok=True)

    md, image_urls = render_markdown(report)
    result = ReportResult(name=report.get("examName") or "", folder=folder)

    assets = folder / "report.assets"
    mapping: Dict[str, Path] = {}
    if options.images and image_urls:
        downloader = ImageDownloader(log=log, threads=options.threads)
        mapping = downloader.download(image_urls, assets)
        result.images = downloader.count
        rel_dir = assets.name  # report.assets/，与 md 同目录，相对引用
        for url, path in mapping.items():
            md = md.replace(f"]({url})", f"]({rel_dir}/{path.name})")

    payload = dict(report)
    payload["markdown"] = md

    for fmt_name in options.formats:
        try:
            if fmt_name == "json":
                target = folder / "report.json"
                target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            elif fmt_name == "md":
                target = folder / "report.md"
                target.write_text(md, encoding="utf-8")
            elif fmt_name == "docx":
                target = folder / "report.docx"
                src = folder / "report.__docx.md"
                src.write_text(md, encoding="utf-8")
                ok, msg = fmt.md_to_docx(src, target)
                src.unlink(missing_ok=True)
                if not ok:
                    result.error = msg
                    continue
            elif fmt_name == "pdf":
                target = folder / "report.pdf"
                src = folder / "report.__pdf.md"
                src.write_text(md, encoding="utf-8")
                ok, msg = fmt.md_to_pdf(src, target, doc_title=report.get("examName") or "")
                src.unlink(missing_ok=True)
                if not ok:
                    result.error = msg
                    continue
            else:  # pragma: no cover
                continue
        except OSError as exc:
            result.error = str(exc)
            continue
        result.files.append(target)
    return result

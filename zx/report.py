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

import base64
import datetime as _dt

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import requests

from . import http
from requests.packages.urllib3.exceptions import InsecureRequestWarning

requests.packages.urllib3.disable_warnings(InsecureRequestWarning)

from . import formats as fmt
from .paths import resolve_root
from .api import AuthError, ZhixueError, jwt_expiry
from .export import ImageDownloader, ExportOptions, _as_url_list, safe_name
from .htmlmd import html_to_markdown, text_only
from .schoolyear import recent_bounds
from .throttle import RiskStop, Throttle

BASE = "https://ali-bg.zhixue.com/api-parentReport/report"
HW_BASE = "https://ali-bg.zhixue.com/api-parentReport"
GECE_BASE = "https://gece.zhixue.com/api-platform-report"
GECE_SCHOOL_BASE = "https://gece.zhixue.com/api-school-book"
# gece 侧的「设备/渠道」签名头：App 每次请求都带，值不随请求变化（实测可复用）
GECE_AUTH = {
    "authtoken": "22af0f0319cba6d74bf3337dace9411f",
    "authtimestamp": "1796950737832",
    "authguid": "29b5ca5b-797a-47cc-8fd2-02cd8e50115f",
    "authbizcode": "0001",
    "channel": "40000561",
}
CST = timezone(timedelta(hours=8))

# 列表接口每页最多返回 10 条（服务端忽略更大的 pageSize），这里只做防死循环保护。
MAX_LIST_PAGES = 500


def _request_workers(client: Any, cap: int = 8) -> int:
    """按限速器的并发上限决定线程池大小（不额外突破用户的限速配置）。"""
    throttle = getattr(client, "throttle", None)
    value = getattr(throttle, "concurrency", 2) if throttle is not None else 2
    try:
        workers = int(value)
    except (TypeError, ValueError):
        workers = 2
    return max(1, min(cap, workers))


def _iter_pages(
    fetch_page: Callable[[int], Any],
    max_pages: int,
    workers: int = 1,
):
    """按页拉取列表；并发>1 时提前预取下一页（服务端只给 hasNextPage）。

    预取最多只会多请求一页（每学年末尾），由全局 Throttle 继续控制请求间隔。
    """
    if workers <= 1:
        for page in range(1, max_pages + 1):
            yield page, fetch_page(page)
        return
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="zx-pages")
    try:
        current = pool.submit(fetch_page, 1)
        speculative = pool.submit(fetch_page, 2) if max_pages >= 2 else None
        for page in range(1, max_pages + 1):
            result = current.result()
            yield page, result
            if page >= max_pages:
                break
            if speculative is not None:
                current = speculative
                speculative = None
            else:
                current = pool.submit(fetch_page, page + 1)
            if page + 1 < max_pages:
                speculative = pool.submit(fetch_page, page + 2)
    finally:
        pool.shutdown(wait=True, cancel_futures=True)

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


def report_folder(root: Path, report: Dict[str, Any]) -> Path:
    """一份考试报告的落盘目录（导出与「跳过已存在」续传共用）。"""
    kind = "作业报告" if report.get("reportType") == "homework" else "考试报告"
    return root / kind / (report.get("date") or "未知日期") / safe_name(
        f"{report.get('examName') or '学情报告'}_{str(report.get('examId'))[:8]}", 100
    )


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
    student_id: str = "1500000100275880990"
    school_id: str = "2300000001000059358"
    clazz_id: str = "1500000100275870109"
    app_token: str = ""            # 作业详情（gece）用的 App token，留空则退化为「仅列表」
    session: requests.Session = field(default_factory=http.new_session, repr=False)
    _gece_token: str = field(default="", init=False, repr=False)
    _gece_exp: int = field(default=0, init=False, repr=False)
    _local: threading.local = field(default_factory=threading.local, init=False, repr=False)

    def __post_init__(self) -> None:
        self.throttle = self.throttle or Throttle()
        self.student_id = self.student_id or "1500000100275880990"
        self.school_id = self.school_id or "2300000001000059358"
        self.clazz_id = self.clazz_id or "1500000100275870109"
        self._configure_session(self.session)

    @staticmethod
    def _configure_session(session: requests.Session) -> None:
        session.trust_env = False
        session.headers.update(
            {
                "Origin": "https://www.zhixue.com",
                "Referer": "https://www.zhixue.com/",
                "Accept": "application/json, text/plain, */*",
                "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15",
            }
        )

    def _http(self) -> requests.Session:
        """每个线程使用自己的 Session（requests.Session 不保证跨线程安全）。"""
        session = getattr(self._local, "session", None)
        if session is None:
            if threading.current_thread() is threading.main_thread():
                session = self.session
            else:
                session = http.new_session()
            self._configure_session(session)
            self._local.session = session
        return session

    # ------------------------------------------------------------ HTTP
    def call(self, path: str, **params: Any) -> Any:
        params["token"] = self.token
        url = BASE + path

        def once() -> Any:
            resp = self._http().get(url, params=params, timeout=self.timeout)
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

    def get(self, base: str, path: str, token: Optional[str] = None,
            headers: Optional[Dict[str, str]] = None, **params: Any) -> Any:
        """任意 host 的 GET（作业列表 / 作业详情 / 作文 topic 用）。"""
        params["token"] = token if token is not None else self.token
        url = base + path

        def once() -> Any:
            resp = self._http().get(url, params=params, timeout=self.timeout)
            if resp.status_code == 429:
                raise RiskStop("报告接口返回 429，已停止")
            if resp.status_code == 404:
                raise ReportError(f"接口不存在（404）：{path}")
            if resp.status_code >= 500:
                raise ReportError(f"接口 {resp.status_code}")
            try:
                data = resp.json()
            except ValueError as exc:  # noqa: TRY003
                raise ReportError(f"接口返回非 JSON：{resp.text[:80]}") from exc
            code = data.get("errorCode")
            if code in (3001, 3002, 3003):
                self.throttle.trip(f"登录态失效（{code}）：请重新获取 token", kind="auth")
                raise AuthError(f"登录态失效（{code}），请重新获取 token")
            if code not in (0, None):
                raise ReportError(f"{data.get('errorInfo') or '接口错误'}（{code}）")
            return data.get("result")

        return self.throttle.call(once)

    def post(self, base: str, path: str, body: Dict[str, Any],
             token: Optional[str] = None, headers: Optional[Dict[str, str]] = None) -> Any:
        """任意 host 的 POST（换 gece token 用）。"""
        url = base + path
        params = {"token": token} if token else None

        def once() -> Any:
            resp = self._http().post(
                url, params=params, json=body, timeout=self.timeout, headers=headers or {}
            )
            if resp.status_code >= 500:
                raise ReportError(f"接口 {resp.status_code}")
            try:
                data = resp.json()
            except ValueError as exc:  # noqa: TRY003
                raise ReportError(f"接口返回非 JSON：{resp.text[:80]}") from exc
            code = data.get("errorCode")
            if code in (3001, 3002, 3003):
                self.throttle.trip(f"登录态失效（{code}）：请重新获取 token", kind="auth")
                raise AuthError(f"登录态失效（{code}），请重新获取 token")
            if code not in (0, None):
                raise ReportError(f"{data.get('errorInfo') or '接口错误'}（{code}）")
            return data.get("result")

        return self.throttle.call(once)

    # ------------------------------------------------------------ 作业报告（另一套接口）
    def _app_auth(self) -> str:
        """作业接口的 token：App token 有效就用它，过期/为空时退回网页 token。

        实测（2026-12-15）gece 的 getStuTokenById 与 ali-bg 的 getHomeworkList /
        getAiCompositionTopic / findStuReport 都接受网页 JWT，所以 App token
        过期后无需重新抓包，直接用网页登录态即可。
        """
        app = (self.app_token or "").strip()
        if app and app != self.token:
            exp = jwt_expiry(app)
            if exp is None or exp > _dt.datetime.now().timestamp() + 30:
                return app
        return self.token

    def homework_list(
        self,
        years: int = 1,
        year_bounds: Optional[Sequence[Tuple[int, int]]] = None,
        progress: Optional[Callable[[str], None]] = None,
    ) -> List[Dict[str, Any]]:
        """`migrate/homework/getHomeworkList`：作业报告 tab 的列表。

        默认取最近 ``years`` 个学年；传入 ``year_bounds``（``(start_ms, end_ms)`` 列表）
        时按给定窗口逐学年拉取（同步功能用它覆盖全部学年）。
        """
        items: List[Dict[str, Any]] = []
        seen: set = set()
        windows = list(year_bounds) if year_bounds is not None else recent_bounds(years)
        say = progress or (lambda *_: None)
        workers = min(2, _request_workers(self))
        for wi, (start_ms, end_ms) in enumerate(windows, start=1):
            def fetch_page(page: int, start_ms: int = start_ms, end_ms: int = end_ms, wi: int = wi):
                say(
                    f"作业报告列表：第 {wi}/{len(windows)} 个学年，第 {page} 页…"
                )
                result = self.get(
                    HW_BASE,
                    "/migrate/homework/getHomeworkList",
                    token=self._app_auth(),
                    studentId=self.student_id,
                    schoolId=self.school_id,
                    curPage=page,
                    pageSize=50,
                    startSchoolYear=start_ms,
                    endSchoolYear=end_ms,
                )
                batch = result or []
                if not isinstance(batch, list):
                    batch = (result or {}).get("list") or []
                return batch

            page_iter = _iter_pages(fetch_page, MAX_LIST_PAGES, workers=workers)
            try:
                for page, batch in page_iter:
                    fresh = 0
                    for item in batch:
                        key = str(item.get("homeworkId") or item.get("homeworkName"))
                        if key in seen:
                            continue
                        seen.add(key)
                        item["_source"] = "homework"
                        items.append(item)
                        fresh += 1
                    # 服务端每页实际只给 10 条（不是请求的 50），不能用 len<50 判断末页
                    if fresh == 0:
                        break
            finally:
                page_iter.close()
        return items

    def gece_token(self) -> str:
        """用 app_token 换 gece 的报告 token（缓存到过期前 60 秒）。"""
        self._need_app_token()
        now = int(_dt.datetime.now().timestamp())
        if self._gece_token and self._gece_exp - 60 > now:
            return self._gece_token
        payload = self.post(
            GECE_SCHOOL_BASE,
            "/api/platform/wow/getStuTokenById",
            {"token": self._app_auth(), "studentId": self.student_id},
            headers=GECE_AUTH,
        )
        token = (payload or {}).get("token") or \
            ((payload or {}).get("result") or {}).get("token") or ""
        if not token:
            raise ReportError(-1, "换 gece token 失败：返回里没有 token")
        try:
            part = token.split(".")[1]
            exp = int(json.loads(base64.urlsafe_b64decode(part + "==")).get("exp") or 0)
        except Exception:  # noqa: BLE001
            exp = now + 3600
        self._gece_token, self._gece_exp = token, exp
        return token

    def homework_info(self, homework_id: str) -> Dict[str, Any]:
        self._need_app_token()
        return self.get(
            GECE_BASE,
            "/api/platform/wow/getHomeworkReportInfo",
            token=self.gece_token(),
            headers=GECE_AUTH,
            examId=homework_id,
            studentId=self.student_id,
            schoolId=self.school_id,
            clazzId=self.clazz_id,
        ) or {}

    def homework_detail(self, homework_id: str) -> Dict[str, Any]:
        self._need_app_token()
        return self.get(
            GECE_BASE,
            "/api/platform/wow/getHomeworkReportDetail",
            token=self.gece_token(),
            headers=GECE_AUTH,
            examId=homework_id,
            studentId=self.student_id,
            schoolId=self.school_id,
            clazzId=self.clazz_id,
        ) or {}

    def composition_report(self, homework_id: str, topic_id: str) -> Dict[str, Any]:
        """AI 作文点评（个性点评/原文/全文润色/逐句批改/好词好句）。"""
        self._need_app_token()
        return self.get(
            GECE_BASE,
            "/api/platform/wow/getPpytReport",
            token=self.gece_token(),
            headers=GECE_AUTH,
            topicId=topic_id,
            businessId=homework_id,
            studentId=self.student_id,
            schoolId=self.school_id,
        ) or {}

    def composition_topics(self, homework_id: str) -> Dict[str, Any]:
        return self.get(
            HW_BASE,
            "/migrate/homework/getAiCompositionTopic",
            token=self._app_auth(),
            examId=homework_id,
            studentId=self.student_id,
            schoolId=self.school_id,
            clazzId=self.clazz_id,
        ) or {}

    def cn_composition_report(self, homework_id: str, topic_id: str) -> Dict[str, Any]:
        """语文作文「评批一体」报告（ali-bg findStuReport）。

        一次请求返回总评 / 全文润色 / 原文点评 / 写作点评四个页签的全部数据
        （在 ``ppytSelfAnalysis`` 里）；平台还没生成点评时返回 ``None``。
        """
        return self.get(
            HW_BASE,
            "/migrate/homework/findStuReport",
            token=self._app_auth(),
            examId=homework_id,
            clazzId=self.clazz_id,
            topicId=topic_id,
            studentId=self.student_id,
            schoolId=self.school_id,
        )

    def _need_app_token(self) -> None:
        if not self._app_auth():
            raise ReportError(-1, "作业详情需要登录态（token）：请先刷新登录态。")

    # ------------------------------------------------------------ 查询
    def subjects(self) -> List[Dict[str, str]]:
        """报告筛选页的学科列表（``getSubject``，接口实际返回 code/name）。"""
        raw = self.call("/getSubject") or []
        out: List[Dict[str, str]] = []
        seen: set = set()
        for entry in raw if isinstance(raw, list) else []:
            if not isinstance(entry, dict):
                continue
            code = str(entry.get("code") or entry.get("subjectCode") or "").strip()
            name = str(entry.get("name") or entry.get("subjectName") or "").strip()
            if not name:
                continue
            code = code.zfill(2) if code.isdigit() else code
            if code in seen:
                continue
            seen.add(code)
            out.append({"code": code, "name": name})
        return out

    def list_reports(
        self,
        report_type: str = "exam",
        years: int = 3,
        keyword: str = "",
        subject: str = "",
        limit: int = 0,
        year_bounds: Optional[Sequence[Tuple[int, int]]] = None,
        progress: Optional[Callable[[str], None]] = None,
        subject_code: str = "",
    ) -> List[Dict[str, Any]]:
        """按学年拉报告列表（``report_type`` 取 exam / homework）。

        ``year_bounds`` 用于指定全部学年窗口（每项 ``(start_ms, end_ms)``）；
        不传则取最近 ``years`` 个学年。
        """
        items: List[Dict[str, Any]] = []
        seen: set = set()
        windows = list(year_bounds) if year_bounds is not None else recent_bounds(years)
        code_text = str(subject_code or "").strip()
        code_text = code_text.zfill(2) if code_text.isdigit() else code_text
        say = progress or (lambda *_: None)
        workers = 1 if limit else min(2, _request_workers(self))
        for wi, (start, end) in enumerate(windows, start=1):
            def fetch_page(page: int, start: int = start, end: int = end, wi: int = wi):
                say(
                    f"考试报告列表：第 {wi}/{len(windows)} 个学年，第 {page} 页…"
                )
                payload: Dict[str, Any] = {
                    "pageIndex": page,
                    "pageSize": 20,
                    "startSchoolYear": start,
                    "endSchoolYear": end,
                    "reportType": report_type,
                    "actualPosition": 0,
                }
                if code_text:
                    payload["subjectCode"] = code_text
                return self.call("/getPageAllExamList", **payload) or {}

            page_iter = _iter_pages(fetch_page, MAX_LIST_PAGES, workers=workers)
            try:
                for page, result in page_iter:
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
            finally:
                page_iter.close()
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
def harvest_app_token(capture_root: Any = None) -> Tuple[str, int]:
    """从抓包目录里挑最新的、未过期的 App token（uid 235c5a2f…）。

    返回 ``(token, exp)``；找不到返回 ``("", 0)``。
    """
    import base64 as _b64
    import glob as _glob
    import os as _os
    import re as _re

    root = str(capture_root or _os.path.join("probe", "cap"))
    best: Tuple[str, int] = ("", 0)
    pattern = _re.compile(r"token=(eyJ[\w-]+\.[\w-]+\.[\w-]+)")
    now = int(_dt.datetime.now().timestamp())
    for path in _glob.glob(_os.path.join(root, "*", "index.jsonl")):
        try:
            with open(path, encoding="utf-8") as handle:
                for line in handle:
                    match = pattern.search(line)
                    if not match:
                        continue
                    token = match.group(1)
                    try:
                        payload = json.loads(_b64.urlsafe_b64decode(token.split(".")[1] + "=="))
                    except Exception:  # noqa: BLE001
                        continue
                    exp = int(payload.get("exp") or 0)
                    uid = str(payload.get("uid") or "")
                    if uid.startswith("235c5a2f") and exp > now and exp > best[1]:
                        best = (token, exp)
        except OSError:
            continue
    return best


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
    tasks: List[Tuple[int, str, Callable[[], Any]]] = []
    for paper_index, paper in enumerate(paper_list, start=1):
        paper_id = str(paper.get("paperId") or "")
        log(
            f"  读取试卷 {paper_index}/{len(paper_list)}："
            f"{paper.get('paperName') or paper_id or '试卷'}"
        )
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
        idx = len(papers)
        papers.append(item)
        if with_topics and paper_id:
            tasks.append((idx, "topics", lambda e=exam_id, p=paper_id: client.topics(e, p)))
            tasks.append((idx, "answerInfo", lambda e=exam_id, p=paper_id: client.answer_info(e, p)))
            if item["showKnowledge"]:
                tasks.append((idx, "knowledge", lambda e=exam_id, p=paper_id: client.knowledge(e, p)))
        if with_sheets and paper_id:
            tasks.append((idx, "sheets", lambda e=exam_id, p=paper_id: client.sheets(e, p)))

    # 同一场考试各科/各接口互相独立：在限速器并发上限内并行，失败语义与顺序调用一致。
    results: Dict[Tuple[int, str], Any] = {}
    if tasks:
        workers = min(len(tasks), _request_workers(client))
        if workers <= 1:
            for idx, kind, fn in tasks:
                try:
                    results[(idx, kind)] = fn()
                except ZhixueError as exc:
                    results[(idx, kind)] = exc
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="zx-report") as pool:
                future_map = {pool.submit(fn): (idx, kind) for idx, kind, fn in tasks}
                for future in as_completed(future_map):
                    key = future_map[future]
                    try:
                        results[key] = future.result()
                    except ZhixueError as exc:
                        results[key] = exc

    for idx, item in enumerate(papers):
        paper_id = item["paperId"]
        if with_topics and paper_id:
            raw_topics = results.get((idx, "topics"))
            if isinstance(raw_topics, ZhixueError):
                log(f"  题目作答获取失败：{raw_topics}")
                raw_topics = []
            item["topics"] = raw_topics if raw_topics is not None else []
            extra = results.get((idx, "answerInfo"))
            if isinstance(extra, ZhixueError):
                log(f"  题型信息获取失败：{extra}")
                extra = {}
            extra = extra or {}
            item["answerInfo"] = extra
            for topic in item["topics"]:
                more = extra.get(int(topic.get("topicNumber") or 0) or -1) or {}
                if more:
                    topic["sectionName"] = more.get("sectionName") or ""
                    topic["difficult"] = more.get("difficult") or ""
                    topic["gradeAvgScore"] = more.get("gradeAvgScore")
            # 解析是否缺失：「题干/答案/解析」全靠 getPaperAnalysis，拿不到就是平台没发布
            # 占位文案（"学校没有制作解析，无法查看"）也不算有解析，见 _has_analysis。
            lacking = [topic for topic in item["topics"] if not _has_analysis(topic)]
            item["missingTopics"] = len(lacking) if item["topics"] else len(extra)
            item["analysisMissing"] = not item["topics"] or bool(lacking)
            if item["showKnowledge"]:
                raw_kn = results.get((idx, "knowledge"))
                if isinstance(raw_kn, ZhixueError):
                    log(f"  知识点获取失败：{raw_kn}")
                else:
                    item["knowledge"] = raw_kn if raw_kn is not None else {}
        if with_sheets and paper_id:
            raw_sheets = results.get((idx, "sheets"))
            if isinstance(raw_sheets, ZhixueError):
                log(f"  答题卡获取失败：{raw_sheets}")
            else:
                item["sheets"] = raw_sheets if raw_sheets is not None else []
    no_data = (
        bool(papers)
        and all(p.get("noMainData") for p in papers)
        and not any(p.get("topics") for p in papers)
        and not any(p.get("sheets") for p in papers)
    )
    result: Dict[str, Any] = {
        "exam": exam,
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
        "noReportData": no_data,
        "fetchedAt": datetime.now(CST).isoformat(timespec="seconds"),
    }
    from . import report_patches as _rp

    result.update(_rp.build_exam_structured(result))
    return result


# ---------------------------------------------------------------- 渲染
def _answer_md(value: Any) -> str:
    """我的答案/正确答案：纯文本或图片链接。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.startswith("http"):
        return f"![]({text})"
    return f"`{text}`" if len(text) <= 24 else text


def _exam_has_applied_patches(report: Dict[str, Any]) -> bool:
    for q in report.get("questions") or []:
        if not isinstance(q, dict):
            continue
        for field in _rp_fields():
            prov = (q.get("provenance") or {}).get(field) or {}
            if prov.get("origin") == "patch":
                return True
    return False


def _rp_fields() -> Tuple[str, ...]:
    from . import report_patches as _rp

    return _rp.FIELDS


def _render_exam_effective(report: Dict[str, Any]) -> Tuple[str, List[str]]:
    """考试报告的 unified v2 渲染：与补丁、JSON 的 effective 使用同一份内容。"""
    from . import report_patches as _rp

    images: List[str] = []
    lines: List[str] = []
    name = report.get("examName") or "学情报告"
    lines += [f"# {name}", ""]
    meta = [
        f"- 类型：{report.get('examTypeName') or type_label(report.get('examType'))}",
        f"- 日期：{report.get('date') or '—'}",
    ]
    if report.get("score") not in (None, "", 0):
        meta.append(f"- 总分：{report.get('score')} / {report.get('standardTotalScore') or '—'}")
    lines += meta + [""]

    lines += ["## 成绩概览", "", "| 科目 | 得分 | 满分 | 得分率 | 年级名次 | 班级名次 |",
              "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for paper in report.get("papers") or []:
        rate = paper.get("scoreRate")
        rate_text = f"{float(rate) * 100:.1f}%" if isinstance(rate, (int, float)) else "—"
        lines.append("| {} | {} | {} | {} | {} | {} |".format(
            paper.get("subjectName") or "（平台未提供）",
            "—" if paper.get("noMainData") else _num(paper.get("userScore")),
            "—" if paper.get("noMainData") else _num(paper.get("standardScore")),
            rate_text,
            paper.get("gradeRank") if paper.get("gradeRank") not in (None, 0) else "—",
            paper.get("clazzRank") if paper.get("clazzRank") not in (None, 0) else "—",
        ))
    lines.append("")

    questions = [q for q in report.get("questions") or [] if isinstance(q, dict)]
    for paper in report.get("papers") or []:
        subject = paper.get("subjectName") or paper.get("paperName") or "逐题明细"
        paper_id = str(paper.get("paperId") or "")
        qs = [q for q in questions if str(q.get("paper_id") or "") == paper_id]
        lines += [f"## {subject}", ""]
        if qs:
            lines += ["### 题目与解析", "",
                      "| 题号 | 题型 | 状态 | 得分/满分 | 知识点 |",
                      "| --- | --- | --- | ---: | --- |"]
            for q in qs:
                score = q.get("score") or {}
                kp_names = "、".join(str(k.get("name") or "") for k in _rp._normalize_kp_items(
                    (q.get("effective") or {}).get("knowledge_points")
                ) if isinstance(k, dict))
                status = q.get("status_label") or ("正确" if q.get("is_correct") is True else "错误" if q.get("is_correct") is False else "—")
                lines.append("| {} | {} | {} | {} / {} | {} |".format(
                    q.get("number") or "—",
                    _normalize_ws(str(q.get("question_type") or ""), 16) or "—",
                    str(status).replace("|", "\\|"),
                    _num(score.get("student")), _num(score.get("standard")),
                    _normalize_ws(kp_names, 60) or "—",
                ))
            lines.append("")
            for q in qs:
                effective = q.get("effective") or {}
                states = (q.get("completeness") or {}).get("effective") or {}
                provenance = q.get("provenance") or {}
                qtype = str(q.get("question_type") or "").strip()
                title = f"### 第 {q.get('index')} 题 · 题号 {q.get('number') or ''}"
                if qtype:
                    title += f" · {qtype}"
                lines += [title, ""]
                for field, label in (("question", "题目"), ("my_answer", "我的作答"),
                                     ("reference_answer", "参考答案"), ("analysis", "解析")):
                    value = effective.get(field) or {}
                    state = states.get(field, "missing")
                    prov = provenance.get(field) or {}
                    tag = _rp.provenance_label(prov)
                    md_text = str(value.get("markdown") or "").strip()
                    body = md_text or str(value.get("text") or "").strip()
                    urls = [str(u) for u in (value.get("images") or []) if str(u).strip()]
                    shown = f"{label}（{tag}）" if tag else label
                    if state == "complete" or (tag and (body or urls)):
                        lines += [f"**{shown}**", ""]
                        if body:
                            lines += [body, ""]
                    elif state == "default_only" and body:
                        lines += [f"**{shown}**", "", body, ""]
                    elif state == "unavailable":
                        # 资源暂时下载失败不是平台缺漏：不能再输出失效图片或提示补录。
                        lines += [f"**{shown}**：图片下载失败，暂不可用，请查看 imageFailures。", ""]
                        continue
                    elif field == "question" and urls:
                        lines += [f"**{label}原图（平台标注，非独立清晰题干）**", ""]
                    else:
                        lines += [f"**{shown}**：平台未提供（可用补丁补录）", ""]
                        continue
                    for img in urls:
                        if img not in md_text and img not in body:
                            alt = "题目原图" if field == "question" else label
                            lines += [f"![{alt}]({img})", ""]
                        if img.startswith(("http://", "https://")) and img not in images:
                            images.append(img)
                kps = _rp._normalize_kp_items(effective.get("knowledge_points"))
                prov = provenance.get("knowledge_points") or {}
                tag = _rp.provenance_label(prov)
                if kps:
                    names = "、".join(str(k.get("name") or "") for k in kps if k.get("name"))
                    lines += [f"**知识点{'（' + tag + '）' if tag else ''}**：{names}", ""]
                elif tag:
                    lines += [f"**知识点（{tag}）**：未填写", ""]

        knowledge = paper.get("knowledge") or {}
        if knowledge:
            rows = []
            for key, label in (("weakKnowledgeInfoList", "薄弱"), ("improvedKnowledgeInfoList", "待提升"), ("graspKnowledgeInfoList", "已掌握")):
                for k in knowledge.get(key) or []:
                    rows.append((label, k))
            if rows:
                lines += ["### 知识点掌握", "", "| 状态 | 知识点 | 得分率 | 错题数 |", "| --- | --- | ---: | ---: |"]
                for label, k in rows:
                    rate = k.get("rate")
                    lines.append("| {} | {} | {} | {} |".format(
                        label, _normalize_ws(str(k.get("knowledgeName") or ""), 60),
                        f"{float(rate) * 100:.0f}%" if isinstance(rate, (int, float)) else "—",
                        k.get("errorTopicCount") or 0,
                    ))
                lines.append("")
        sheets = paper.get("sheets") or []
        if sheets:
            lines += ["### 作答原卷", ""]
            for index, url in enumerate(sheets, start=1):
                lines += [f"第 {index} 页", "", f"![]({url})", ""]
                if url not in images:
                    images.append(url)
    return "\n".join(lines).rstrip() + "\n", images


def render_markdown(report: Dict[str, Any]) -> Tuple[str, List[str]]:
    """返回 (Markdown, 图片 URL 列表)。"""

    if _exam_has_applied_patches(report) and report.get("questions"):
        return _render_exam_effective(report)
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

    no_data = bool(report.get("noReportData"))
    if no_data:
        lines.extend(
            [
                "> ℹ **暂无报告数据**：平台未开放本场考试的成绩与逐题明细（手机端同样只有名称/类型）。"
                "列表信息与原始字段已保留在 JSON 中。",
                "",
            ]
        )

    # 解析缺失汇总（放在最显眼的位置）
    missing_papers = [] if no_data else [p for p in (report.get("papers") or []) if p.get("analysisMissing")]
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
    lines.append("| 科目 | 得分 | 满分 | 得分率 | 年级名次 | 班级名次 |")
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
                paper.get("gradeRank") if paper.get("gradeRank") not in (None, 0) else "—",
                paper.get("clazzRank") if paper.get("clazzRank") not in (None, 0) else "—",
            )
        )
    lines.append("")

    for paper in report.get("papers") or []:
        if no_data:
            continue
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
    failures = report.get("imageFailures") or []
    if failures:
        from . import formats as _fmt

        md = _fmt.replace_failed_images(
            md,
            {
                f.get("url"): f.get("reason") or "未知原因"
                for f in failures
                if isinstance(f, dict) and f.get("url")
            },
        )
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
    has_analysis = _has_analysis(topic)
    analysis = html_to_markdown(topic.get("analysisHtml") or "", collect_images=images) if has_analysis else ""
    if analysis.strip():
        out.extend(["**解析**", "", analysis.strip(), ""])
    if topic.get("topicAnalysisImgUrl"):
        images.append(topic["topicAnalysisImgUrl"])
        out.extend([f"![]({topic['topicAnalysisImgUrl']})", ""])
    if not has_analysis:
        out.extend(["> ⚠ **解析暂缺**：平台未发布本题解析，需用户补充。", ""])
    return out


_ANALYSIS_PLACEHOLDERS = ("没有制作解析", "无法查看", "暂无解析", "解析暂缺", "无解析")


def _has_analysis(topic: Dict[str, Any]) -> bool:
    """是否拿到了题干/答案/解析（`getPaperAnalysis` 有数据）。"""
    if str(topic.get("topicAnalysisImgUrl") or "").strip():
        return True
    text = str(topic.get("analysisHtml") or "").strip()
    if not text:
        return False
    # 平台对「学校没有制作解析」的题目会返回占位文案（如 "学校没有制作解析，无法查看"），
    # 不算有解析，避免逐题表解析列误标 ✓。
    return not any(ph in text for ph in _ANALYSIS_PLACEHOLDERS)


# ---------------------------------------------------------------- 导出
@dataclass
class ReportResult:
    name: str
    folder: Path
    files: List[Path] = field(default_factory=list)
    images: int = 0
    error: str = ""
    skipped: bool = False


def export_report(
    report: Dict[str, Any],
    root: Path,
    options: ExportOptions,
    *,
    log: Callable[[str], None] = lambda *_: None,
    downloader: Optional[ImageDownloader] = None,
) -> ReportResult:
    """把一份报告写盘：``<root>/<类型>/<日期>/<考试名>/``。"""
    root, note = resolve_root(Path(root))
    if note:
        log(note.splitlines()[0])
    folder = report_folder(root, report)
    if (options.duplicate or "overwrite") == "skip" and folder.is_dir() and any(folder.iterdir()):
        log(f"  跳过（已存在）：{folder}")
        return ReportResult(name=report.get("examName") or "", folder=folder, skipped=True)
    folder.mkdir(parents=True, exist_ok=True)

    from . import report_patches as _rp

    base_report = report
    old_questions = report.get("questions") or []
    if report.get("schema_version") != _rp.REPORT_SCHEMA_VERSION or any(
        not isinstance(q, dict) or "original" not in q or "effective" not in q for q in old_questions
    ):
        # 兼容旧版/仅原始数据的考试报告，先补全 v2 再合并补丁。
        base_report = dict(report)
        base_report.update(_rp.build_exam_structured(base_report))
    store = getattr(options, "patch_store", None)
    if store is None and getattr(options, "apply_patches", True):
        patches_root = getattr(options, "patches_dir", None)
        store = _rp.PatchStore(patches_root) if patches_root is not None else _rp.PatchStore()
    if base_report.get("questions"):
        merged = _rp.apply_report_patches(
            base_report, store=store, assets_dir=folder / "report.assets", assets_prefix="report.assets"
        )
    else:
        # 平台未发布任何逐题明细：仍是合法的 v2 报告，只是没有可合并的题目。
        merged = dict(base_report)
        merged.setdefault("patch_issues", [])
    md, image_urls = render_markdown(merged)
    result = ReportResult(name=report.get("examName") or "", folder=folder)

    assets = folder / "report.assets"
    mapping: Dict[str, Path] = {}
    failed: Dict[str, str] = {}
    rel_dir = assets.name  # report.assets/，与 md 同目录，相对引用
    all_urls = list(dict.fromkeys(
        [u for u in list(image_urls) + fmt.collect_payload_image_urls(merged)
         if str(u).startswith(("http://", "https://"))]
    ))
    if options.images and all_urls:
        pool = downloader or ImageDownloader(log=log, threads=options.threads)
        mapping = pool.download(all_urls, assets)
        result.images = len(mapping)
        failed = fmt.parse_download_failures(pool.failed)
        # 共享下载器会累积多个报告的失败记录，这里只保留本报告的 URL。
        allowed = set(all_urls)
        failed = {url: reason for url, reason in failed.items() if url in allowed}
    if mapping:
        for url, path in mapping.items():
            md = md.replace(f"]({url})", f"]({rel_dir}/{path.name})")
    if failed:
        merged = _rp.mark_unavailable_images(merged, failed)
        md = fmt.replace_failed_images(md, failed)

    local_map = {url: f"{rel_dir}/{path.name}" for url, path in mapping.items()}
    payload = fmt.localize_urls(merged, local_map) if local_map else dict(merged)
    if isinstance(payload, dict):
        payload["markdown"] = md
        if failed:
            payload["imageFailures"] = [{"url": u, "reason": r} for u, r in failed.items()]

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

"""智学网接口客户端。

认证方式（2026-12 实测）
------------------------
所有请求只需要一个 JWT ``token``：

* 网页报告族（考试 / 试卷 / 错题本 / 原卷，域名 www.zhixue.com）：
  请求头带 ``XToken: <token>`` 以及四个固定签名头
  ``authbizcode=0001 / authguid / authtimestamp / authtoken``，
  其中 ``authtoken = md5(authguid + authtimestamp + "iflytek!@#123student")``。
  实测**不需要任何 Cookie**。
* 手机 app 族（作业、错题本服务，域名 mhw.zhixue.com）：
  请求头带 ``sucUserToken: <token>``（GET 还要在 query 里带 ``token``）。

``token`` 由网页登录后的 ``/container/app/token/getToken``（四个签名头 + 登录
Cookie）下发，也即“从 Chrome 自动获取”要拿的东西。
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Iterator, List, Optional

import requests

from .schoolyear import bounds, current_year_start
from .throttle import RiskStop, Throttle, TransientError, looks_like_rate_limit

WWW = "https://www.zhixue.com"
MHW = "https://mhw.zhixue.com"
AUTH_SALT = "iflytek!@#123student"

UA_WEB = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)
UA_APP = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 16_2 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148"
)

#: 40217：暂时未收集到试题信息（该场考试没有做试题采集，错题本不可用）
CODE_NO_TOPICS = 40217
#: 3001：登录态失效
CODE_AUTH_EXPIRED = 3001


class ZhixueError(RuntimeError):
    """接口返回了非成功状态。"""

    def __init__(self, code: Any, message: str = "", path: str = ""):
        self.code = code
        self.message = message or "未知错误"
        self.path = path
        super().__init__(f"[{code}] {self.message}" + (f" ({path})" if path else ""))


class AuthError(ZhixueError):
    """token 失效，需要重新获取。"""


class NoTopicData(ZhixueError):
    """该场考试/该科没有试题采集数据（errorCode=40217）。"""


@dataclass(frozen=True)
class TokenCheck:
    """登录态校验的结果：区分「已失效」和「暂时没法确认」。"""

    status: str  # valid | missing | expired | error
    message: str = ""
    code: Any = None

    @property
    def ok(self) -> bool:
        return self.status == "valid"


@dataclass
class AcademicYear:
    code: str
    name: str
    begin_ms: int
    end_ms: int

    @classmethod
    def from_raw(cls, raw: Dict[str, Any]) -> "AcademicYear":
        return cls(
            code=str(raw.get("code") or ""),
            name=str(raw.get("name") or raw.get("code") or ""),
            begin_ms=int(raw.get("beginTime") or 0),
            end_ms=int(raw.get("endTime") or 0),
        )


def _ok_codes(code: Any) -> bool:
    return code in (0, 200, "0", "200", "000000")


class ZhixueClient:
    """一个 token 对应一个客户端。线程安全（每个线程复用自己的 Session）。"""

    def __init__(
        self,
        token: str,
        uid: str = "",
        timeout: float = 30.0,
        retries: int = 2,
        log=None,
        session_id: str = "",
        throttle: Optional[Throttle] = None,
    ):
        self.token = (token or "").strip()
        self.uid = str(uid or "").strip()
        # 少数「容器类」接口只认网页会话 cookie，不认 XToken
        self.session_id = (session_id or "").strip()
        self.timeout = timeout
        self.retries = retries
        # 共享限速器：随机间隔 + 并发上限 + 退避重试 + 风控熔断
        self.throttle = throttle or Throttle(retries=retries)
        self._log = log or (lambda *_: None)
        self._local = threading.local()

    # ------------------------------------------------------------------ 会话
    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            session.trust_env = False
            session.verify = False
            requests.packages.urllib3.disable_warnings()
            self._local.session = session
        return session

    @staticmethod
    def _auth_headers() -> Dict[str, str]:
        guid = str(uuid.uuid4())
        stamp = str(int(time.time() * 1000))
        digest = hashlib.md5((guid + stamp + AUTH_SALT).encode()).hexdigest()
        return {
            "authbizcode": "0001",
            "authguid": guid,
            "authtimestamp": stamp,
            "authtoken": digest,
        }

    def _www_headers(self) -> Dict[str, str]:
        headers = {
            "User-Agent": UA_WEB,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": WWW + "/htm-vessel/",
            "XToken": self.token,
        }
        headers.update(self._auth_headers())
        return headers

    def _app_headers(self, post: bool = False) -> Dict[str, str]:
        headers = {
            "User-Agent": UA_APP,
            "Accept": "*/*" if post else "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh-Hans;q=0.9",
            "appName": "com.zhixue.student",
            "sucOriginAppKey": "zhixue_student",
            "sucUserToken": self.token,
        }
        if post:
            headers["Content-Type"] = "application/json"
            headers["Authorization"] = self.token
            headers["Origin"] = MHW
            headers["Referer"] = MHW + "/zhixuestudent/views/homeworkReport/homework-report.html"
        return headers

    # ------------------------------------------------------------------ 请求
    # ------------------------------------------------------------------ 熔断
    def _auth_stop(self, code: Any, message: str, path: str) -> "AuthError":
        """登录态失效：标记熔断，避免继续用坏 token 刷接口。"""
        self.throttle.trip(f"登录态失效（{code}）：{message or '请重新登录'}", kind="auth")
        return AuthError(code, message, path)

    def _note_rate(self, code: Any, message: str) -> None:
        if code == 429 or looks_like_rate_limit(message):
            self.throttle.trip(f"被限流（{code} {message}），已停止", kind="rate")

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> requests.Response:
        def once() -> requests.Response:
            try:
                response = self._session().request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:  # 网络抖动：交给退避重试
                raise TransientError(str(exc)) from exc
            response.encoding = "utf-8"
            if response.status_code == 429:
                raise RiskStop("请求太频繁（HTTP 429），已停止后续请求", kind="rate", code=429)
            if response.status_code >= 500:
                raise TransientError(f"HTTP {response.status_code}")
            return response

        try:
            return self.throttle.call(once)
        except RiskStop:
            raise
        except TransientError as exc:
            raise ZhixueError(
                "NETWORK", f"网络请求失败：{exc}（已重试 {self.throttle.retries} 次）", url
            ) from exc

    def _parse(self, response: requests.Response, path: str) -> Dict[str, Any]:
        try:
            return response.json()
        except ValueError:
            raise ZhixueError(
                response.status_code, f"返回内容不是 JSON：{response.text[:120]}", path
            ) from None

    def _www_get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        url = WWW + path
        response = self._request("GET", url, params=params, headers=self._www_headers())
        data = self._parse(response, path)
        code = data.get("errorCode")
        if code == CODE_AUTH_EXPIRED:
            raise self._auth_stop(code, str(data.get("errorInfo") or "登录态失效"), path)
        if not _ok_codes(code):
            message = str(data.get("errorInfo") or "")
            self._note_rate(code, message)
            raise ZhixueError(code, message, path)
        return data.get("result")

    def _app_get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        query = dict(params or {})
        query["token"] = self.token
        url = MHW + path
        response = self._request("GET", url, params=query, headers=self._app_headers())
        data = self._parse(response, path)
        code = data.get("code", data.get("errorCode"))
        if code == CODE_AUTH_EXPIRED:
            raise self._auth_stop(code, str(data.get("info") or data.get("errorInfo") or ""), path)
        if not _ok_codes(code):
            message = str(data.get("info") or data.get("errorInfo") or "")
            self._note_rate(code, message)
            raise ZhixueError(code, message, path)
        return data.get("result")

    def _app_post(
        self, path: str, params: Optional[Dict[str, Any]] = None, base: Optional[Dict[str, Any]] = None
    ) -> Any:
        url = MHW + path
        body = {
            "base": base
            or {
                "appId": "APP",
                "extend": {},
                "packageName": "",
                "sysType": "",
                "sysVersion": "",
            },
            "params": params or {},
        }
        response = self._request("POST", url, json_body=body, headers=self._app_headers(post=True))
        data = self._parse(response, path)
        code = data.get("code", data.get("errorCode"))
        if code == CODE_AUTH_EXPIRED:
            raise self._auth_stop(code, str(data.get("info") or data.get("errorInfo") or ""), path)
        if not _ok_codes(code):
            message = str(data.get("info") or data.get("errorInfo") or "")
            self._note_rate(code, message)
            raise ZhixueError(code, message, path)
        return data.get("result")

    # ------------------------------------------------------------- 账号/校验
    def check_token_result(self) -> TokenCheck:
        """向平台校验 token，返回带原因的结果（不抛业务异常）。

        ``checkToken`` 成功时 ``result`` 是空字符串，所以只看 errorCode。
        只有平台明确返回登录失效才是 ``expired``；网络、限流或其他接口
        错误归为 ``error``，不能据此断言用户的登录态已经失效。
        """
        if not self.token:
            return TokenCheck("missing", "尚未设置登录态")
        try:
            self._www_get("/container/app/checkToken", {"token": self.token})
        except AuthError as exc:
            return TokenCheck("expired", exc.message or "登录态已失效", exc.code)
        except RiskStop as exc:
            return TokenCheck("error", str(exc), exc.code)
        except ZhixueError as exc:
            return TokenCheck("error", exc.message or "平台返回了未知错误", exc.code)
        return TokenCheck("valid")

    def check_token(self) -> bool:
        """校验 token 是否有效（兼容旧接口；需要原因时用 :meth:`check_token_result`）。"""
        return self.check_token_result().ok

    # -------------------------------------------------------------- 账号画像
    def account_profile(self) -> Dict[str, Any]:
        """学校/年级/校区等画像信息（家长端 clazzs 接口）。

        网页端拿不到独立的「年级/地区筛选项」，这些维度只能从学校信息里推。
        """
        if not self.session_id:
            raise ZhixueError(
                0,
                "缺少 tlsysSessionId：点「从 Chrome 自动获取」登录后自动补齐",
                "/container/contact/parent/clazzs/",
            )
        session = self._session()
        for name, value in (("tlsysSessionId", self.session_id), ("ui", self.uid)):
            if value:
                session.cookies.set(name, value, domain="www.zhixue.com")
        response = session.get(
            WWW + "/container/contact/parent/clazzs/",
            headers=self._www_headers(),
            timeout=self.timeout,
            verify=False,
        )
        # 这个接口不套 {errorCode, result} 信封，直接返回对象
        result = response.json() if response.text.strip().startswith("{") else {}
        if not isinstance(result, dict):
            result = {}
        school = result.get("school") or {}
        clazzs = result.get("clazzsInSchool") or []
        first = clazzs[0] if clazzs else {}
        division = first.get("division") or {}
        grade = division.get("grade") or {}
        return {
            "schoolId": school.get("id") or "",
            "schoolName": school.get("name") or "",
            "schoolCode": school.get("code") or "",
            "provinceId": school.get("provinceId") or "",
            "cityId": school.get("cityId") or "",
            "areaId": school.get("areaId") or "",
            "phaseName": (school.get("phase") or {}).get("name") or "",
            "gradeName": grade.get("name") or "",
            "gradeCode": grade.get("code") or "",
            "divisionName": division.get("name") or "",
            "clazzLabel": first.get("clazzLabel") or "",
            "clazzCount": len(clazzs),
        }

    # ------------------------------------------------------------------ 考试
    def academic_years(self) -> List[AcademicYear]:
        raw = self._www_get("/zhixuebao/base/common/academicYear") or []
        years = [AcademicYear.from_raw(item) for item in raw]
        for year in years:
            if year.begin_ms <= 0 or year.end_ms <= 0:
                start, end = bounds(int(year.code.split("-")[0] or 0) or current_year_start())
                year.begin_ms, year.end_ms = start, end
        # 服务端顺序不稳定：统一按学年代码倒序，保证 [0] 是最新学年
        years.sort(key=lambda item: item.code, reverse=True)
        newest = current_year_start()
        if not any(y.code.startswith(str(newest)) for y in years):
            start, end = bounds(newest)
            years.insert(0, AcademicYear(f"{newest}-{newest + 1}", f"{newest}-{newest + 1} 学年", start, end))
        return years

    def iter_exams(
        self, year: AcademicYear, page_size: int = 20, max_pages: int = 50
    ) -> Iterator[Dict[str, Any]]:
        page = 1
        while page <= max_pages:
            result = (
                self._www_get(
                    "/zhixuebao/report/exam/getUserExamList",
                    {
                        "pageIndex": page,
                        "pageSize": page_size,
                        "startSchoolYear": year.begin_ms,
                        "endSchoolYear": year.end_ms,
                    },
                )
                or {}
            )
            for exam in result.get("examList") or []:
                exam = dict(exam)
                exam["_year"] = year.code
                yield exam
            if not result.get("hasNextPage"):
                break
            page += 1

    def exams(self, years: Optional[Iterable[AcademicYear]] = None) -> List[Dict[str, Any]]:
        """按学年拉取全部考试（默认最近三个学年）。"""
        chosen = list(years) if years else self.academic_years()[:3]
        collected: Dict[str, Dict[str, Any]] = {}
        for year in chosen:
            for exam in self.iter_exams(year):
                collected.setdefault(str(exam.get("examId")), exam)
        exams = list(collected.values())
        exams.sort(key=lambda item: int(item.get("examCreateDateTime") or 0), reverse=True)
        return exams

    def recent_exam(self) -> Dict[str, Any]:
        result = self._www_get("/zhixuebao/report/exam/getRecentExam") or {}
        return result.get("examInfo") or {}

    def report_main(self, exam_id: str) -> Dict[str, Any]:
        """考试总览：科目/试卷列表与成绩。"""
        return self._www_get("/zhixuebao/report/exam/getReportMain", {"examId": exam_id}) or {}

    def papers(self, exam_id: str) -> List[Dict[str, Any]]:
        return list(self.report_main(exam_id).get("paperList") or [])

    # ------------------------------------------------------------ 试卷/错题本
    def checksheet(self, exam_id: str, paper_id: str) -> Dict[str, Any]:
        """答题卡（扫描原件）：sheetImages 为带签名的图片地址列表。"""
        result = self._www_get(
            "/zhixuebao/report/checksheet/", {"examId": exam_id, "paperId": paper_id}
        ) or {}
        if isinstance(result.get("sheetImages"), str):
            try:
                result["sheetImagesList"] = json.loads(result["sheetImages"])
            except json.JSONDecodeError:
                result["sheetImagesList"] = []
        else:
            result["sheetImagesList"] = result.get("sheetImages") or []
        if isinstance(result.get("sheetDatas"), str):
            try:
                result["sheetDatasObj"] = json.loads(result["sheetDatas"])
            except json.JSONDecodeError:
                result["sheetDatasObj"] = {}
        else:
            result["sheetDatasObj"] = result.get("sheetDatas") or {}
        return result

    def error_book(self, exam_id: str, paper_id: str) -> List[Dict[str, Any]]:
        """错题本题目列表。没有试题采集时抛 :class:`NoTopicData`。"""
        url_path = "/zhixuebao/report/paper/getLostTopicAndAnalysis"
        try:
            result = self._www_get(url_path, {"examId": exam_id, "paperId": paper_id}) or {}
        except ZhixueError as exc:
            if exc.code == CODE_NO_TOPICS:
                raise NoTopicData(exc.code, exc.message, url_path) from None
            raise
        analysis = result.get("wrongTopicAnalysis") or {}
        return list(analysis.get("topicList") or [])

    # ------------------------------------------------------------------ 作业
    def subjects(self) -> List[Dict[str, Any]]:
        return list(self._app_post("/hw/answer/homework/subjects", {}) or [])

    def iter_homeworks(
        self,
        subject_code: str = "-1",
        complete_status: int = 1,
        page_size: int = 20,
        since_ms: Optional[int] = None,
        max_items: int = 2000,
    ) -> Iterator[Dict[str, Any]]:
        cursor = int(since_ms or time.time() * 1000)
        count = 0
        while count < max_items:
            result = (
                self._app_get(
                    "/homework_middle_service/stuapp/getStudentHomeWorkList",
                    {
                        "completeStatus": complete_status,
                        "createTime": cursor,
                        "pageIndex": 2,
                        "pageSize": page_size,
                        "subjectCode": subject_code,
                    },
                )
                or {}
            )
            items = result.get("list") or []
            if not items:
                break
            for item in items:
                yield item
                count += 1
            if len(items) < page_size:
                break
            cursor = int(items[-1].get("beginTime") or cursor)

    def homework_detail(self, homework: Dict[str, Any]) -> Dict[str, Any]:
        """作业详情（题库作业/自由出题共用）。"""
        return {
            "report": self._app_post(
                "/hwreport/question/getStuReportDetail",
                {
                    "hwId": homework["hwId"],
                    "stuHwId": homework["stuHwId"],
                    "studentId": self.uid,
                },
            ),
            "attachments": self._app_post(
                "/hw/homework/attachment/list",
                {
                    "hwId": homework["hwId"],
                    "stuHwId": homework["stuHwId"],
                    "studentId": self.uid,
                },
            ),
        }

    def clock_homework(self, homework: Dict[str, Any]) -> Dict[str, Any]:
        return self._app_post(
            "/hw/clock/answer/getClockHomeworkDetail",
            {
                "hwId": homework["hwId"],
                "stuHwId": homework["stuHwId"],
                "studentId": self.uid,
            },
        )


def jwt_expiry(token: str) -> Optional[float]:
    """解析 JWT 的 exp（秒级时间戳）；解析失败返回 None。"""
    parts = (token or "").split(".")
    if len(parts) < 2:
        return None
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        raw = json.loads(base64.urlsafe_b64decode(payload.encode()))
    except Exception:  # noqa: BLE001 - 非法 token 一律当无法解析
        return None
    exp = raw.get("exp")
    return float(exp) if isinstance(exp, (int, float)) else None


def _browser_headers() -> Dict[str, str]:
    """模拟网页端请求头（含 iflytek 网关签名）。"""
    guid = str(uuid.uuid4())
    stamp = str(int(time.time() * 1000))
    return {
        "User-Agent": UA_WEB,
        "Accept": "application/json, text/plain, */*",
        "Referer": WWW + "/htm-vessel/",
        "appName": "com.iflytek.zxzy.web.zx.stu",
        "authbizcode": "0001",
        "authguid": guid,
        "authtimestamp": stamp,
        "authtoken": hashlib.md5((guid + stamp + AUTH_SALT).encode()).hexdigest(),
    }


def fetch_current_user(
    cookies: Dict[str, str], timeout: float = 15.0
) -> Optional[Dict[str, Any]]:
    """用浏览器 Cookie 查当前登录用户。

    关键：智学网给**未登录访客**也会下发 ``tlsysSessionId``（一个匿名 UUID），
    所以“Cookie 里有 tlsysSessionId”不等于“已登录”。这个接口未登录时返回
    3002，只有真登录后才返回 ``result={id,name,...}``。
    """
    session = requests.Session()
    session.trust_env = False
    session.verify = False
    response = session.get(
        WWW + "/container/getCurrentUser",
        headers=_browser_headers(),
        cookies=dict(cookies),
        timeout=timeout,
    )
    try:
        data = response.json()
    except ValueError:
        return None
    if not _ok_codes(data.get("errorCode")):
        return None
    result = data.get("result")
    return result if isinstance(result, dict) else None


def fetch_xtoken(
    tlsys_session_id: str = "",
    uid: str = "",
    timeout: float = 20.0,
    cookies: Optional[Dict[str, str]] = None,
) -> str:
    """用网页登录 Cookie 换取 JWT token。

    需要浏览器里 ``www.zhixue.com`` 的登录态（``tlsysSessionId``），
    这正是“从 Chrome 自动获取”要拿的东西。传 ``cookies`` 时优先用整套
    Cookie（更接近浏览器真实请求），否则退回 ``tlsysSessionId`` + ``ui``。
    """
    headers = _browser_headers()
    jar = {k: v for k, v in (cookies or {}).items() if v}
    if tlsys_session_id:
        jar.setdefault("tlsysSessionId", tlsys_session_id)
    if uid:
        jar.setdefault("ui", uid)
    session = requests.Session()
    session.trust_env = False
    session.verify = False
    response = session.get(
        WWW + "/container/app/token/getToken",
        headers=headers,
        cookies=jar,
        timeout=timeout,
    )
    try:
        data = response.json()
    except ValueError:
        raise ZhixueError("BAD_RESPONSE", response.text[:120], "getToken") from None
    if not _ok_codes(data.get("errorCode")):
        raise ZhixueError(
            data.get("errorCode"),
            str(data.get("errorInfo") or "换 token 失败，登录可能已失效"),
            "getToken",
        )
    token = data.get("result")
    if isinstance(token, dict):
        token = token.get("token") or token.get("xtoken")
    if not token:
        raise ZhixueError("NO_TOKEN", "接口没有返回 token", "getToken")
    return str(token)

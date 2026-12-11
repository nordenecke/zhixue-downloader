"""试卷库（App「试卷库」/ secretpaper）客户端。

抓包确认（见 ``probe/cap/20261210-095631``，鸿蒙版 App）：

    GET  https://api.zzclass.com/api-rr/secretpaper/zx/getAllSubjects
    GET  https://api.zzclass.com/api-rr/secretpaper/zx/getConditions
    GET  https://api.zzclass.com/api-rr/secretpaper/zx/getCityList?provinceId=881
    POST https://api.zzclass.com/api-rr/secretpaper/zx/getQualityPaperList
         {"provinceId":"881","cityId":"","gradeCode":"12","subjectCode":"02",
          "yearCode":"","pageIndex":1,"pageSize":10}
    GET  https://api.zzclass.com/api-rr/secretpaper/zx/getSecretPaperInfo?paperId=..&code=..

鉴权只认三个请求头：

    AT / AX-AT   同一个 zzclass JWT（约 10 天有效期）
    AX-UI        设备号，等同 ``getZxBusinessVirtualAccount`` 返回的 ``axId``

这个 token 不能凭智学网 JWT 换（实测返回 ``3001 token已过期``），也不能自己签
（``getZxBusinessVirtualAccount`` 需要 AX-SIGN 签名）。所以本模块的做法是：
用工具抓一次包，再从抓包文件里把 ``AT`` / ``AX-UI`` 提取出来存进配置。
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

from . import http

from .throttle import RiskStop, Throttle, TransientError, looks_like_rate_limit

API_BASE = "https://api.zzclass.com/api-rr/secretpaper/zx"
DEFAULT_UA = (
    "Mozilla/5.0 (Linux; Android 10; Phone; ZhiXueOpenHarmony; OpenHarmony 4.1) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.0.0 Safari/537.36"
)


class SecretPaperError(RuntimeError):
    """接口返回的 errorCode 非 0。"""

    def __init__(self, code: Any, message: str, path: str = ""):
        self.code = code
        self.message = message
        self.path = path
        super().__init__(f"{message}（errorCode={code}{', ' + path if path else ''}）")


@dataclass
class Paper:
    """试卷列表里的一项。"""

    id: str
    code: str
    title: str
    subject_code: str = ""
    subject_name: str = ""
    grade_code: str = ""
    grade_name: str = ""
    province_name: str = ""
    exam_type: str = ""
    exam_type_txt: str = ""
    topic_count: int = 0
    knowledge_count: int = 0
    thumbnail: str = ""
    date_ms: int = 0
    raw: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_list_item(cls, item: Dict[str, Any]) -> "Paper":
        subj = item.get("subject") or {}
        return cls(
            id=str(item.get("id") or ""),
            code=str(item.get("code") or ""),
            title=str(item.get("title") or ""),
            subject_code=str(subj.get("code") or ""),
            subject_name=str(subj.get("name") or ""),
            grade_code=str(item.get("gradeCode") or ""),
            province_name=str(item.get("provinceName") or (item.get("province") or {}).get("value") or ""),
            exam_type=str(item.get("examType") or ""),
            exam_type_txt=str(item.get("examTypeTxt") or ""),
            topic_count=int(item.get("topicCount") or 0),
            knowledge_count=int(item.get("knowledgeCount") or 0),
            thumbnail=str(item.get("thumbnail") or ""),
            date_ms=int(item.get("dateTime") or item.get("createTime") or 0),
            raw=item,
        )


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def safe_filename(name: str, max_len: int = 80) -> str:
    """把试卷标题变成安全的文件名。"""
    name = _clean(name).replace("/", "_").replace("\\", "_")
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name).strip(" .")
    if len(name) > max_len:
        name = name[:max_len].rstrip(" .")
    return name or "未命名"


class SecretPaperClient:
    """试卷库接口客户端。"""

    def __init__(self, ax_token: str, ax_ui: str, timeout: float = 20.0,
                 throttle: Optional[Throttle] = None,
                 user_agent: str = DEFAULT_UA):
        if not ax_token:
            raise ValueError("缺少 axToken：先抓一次包，再用 --harvest 提取")
        self.ax_token = ax_token
        self.ax_ui = ax_ui
        self.timeout = timeout
        self.session = http.new_session()
        self.session.headers.update({
            "User-Agent": user_agent,
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://h5.zzclass.com",
            "Referer": "https://h5.zzclass.com/",
            "AT": ax_token,
            "AX-AT": ax_token,
            "AX-UI": ax_ui,
        })

        # 全局限速/熔断器（可与其它客户端共享）
        self.throttle = throttle or Throttle()

    # ---- 底层 ---------------------------------------------------------------
    def _call(self, method: str, path: str, *, params: Optional[Dict[str, Any]] = None,
              payload: Optional[Dict[str, Any]] = None) -> Any:
        url = f"{API_BASE}/{path.lstrip('/')}"

        def once() -> Any:
            try:
                r = self.session.request(method, url, params=params, json=payload,
                                         timeout=self.timeout)
            except requests.RequestException as exc:
                raise TransientError(f"请求失败：{exc}") from exc
            if r.status_code == 429:
                raise RiskStop("请求太频繁（HTTP 429），已停止后续请求", kind="rate", code=429)
            if r.status_code >= 500:
                raise TransientError(f"HTTP {r.status_code}")
            return r

        try:
            resp = self.throttle.call(once)
        except RiskStop:
            raise
        except TransientError as exc:
            raise SecretPaperError("network", f"{exc}（已重试 {self.throttle.retries} 次）", path) from exc
        if resp.status_code >= 400:
            raise SecretPaperError(resp.status_code, f"HTTP {resp.status_code}", path)
        try:
            data = resp.json()
        except ValueError as exc:
            raise SecretPaperError("bad-json", f"返回不是 JSON：{resp.text[:120]}", path) from exc
        code = data.get("errorCode", data.get("code"))
        if code not in (0, "0", None):
            message = str(data.get("errorInfo") or data.get("message") or "接口报错")
            if code in (3001, 3002):
                self.throttle.trip(f"试卷库 token 失效（{code} {message}），请重新抓包提取", kind="auth")
            elif code == 429 or looks_like_rate_limit(message):
                self.throttle.trip(f"被限流（{code} {message}），已停止", kind="rate")
            raise SecretPaperError(code, message, path)
        return data.get("result")

    # ---- 筛选条件 -----------------------------------------------------------
    def subjects(self) -> List[Dict[str, str]]:
        return list(self._call("GET", "getAllSubjects") or [])

    def conditions(self) -> Dict[str, List[Dict[str, Any]]]:
        res = self._call("GET", "getConditions") or {}
        return {
            "provinces": list(res.get("provinceList") or []),
            "grades": list(res.get("gradeList") or []),
            "years": list(res.get("yearList") or []),
        }

    def cities(self, province_id: str) -> List[Dict[str, Any]]:
        return list(self._call("GET", "getCityList", params={"provinceId": province_id}) or [])

    # ---- 列表 ---------------------------------------------------------------
    def papers(self, *, province_id: str = "", city_id: str = "", grade_code: str = "",
               subject_code: str = "", year_code: str = "", page: int = 1,
               page_size: int = 20) -> Tuple[int, List[Paper]]:
        payload = {
            "provinceId": str(province_id), "cityId": str(city_id),
            "gradeCode": str(grade_code), "subjectCode": str(subject_code),
            "yearCode": str(year_code), "pageIndex": int(page), "pageSize": int(page_size),
        }
        res = self._call("POST", "getQualityPaperList", payload=payload) or {}
        block = res.get("secretPapers") or {}
        total = int(block.get("totalCount") or 0)
        items = [Paper.from_list_item(it) for it in (block.get("papersList") or [])]
        return total, items

    def iter_papers(self, *, limit: int = 0, page_size: int = 20, **filters: Any) -> Iterable[Paper]:
        """逐页拉取，最多 ``limit`` 条（0 = 不限）。"""
        page, got = 1, 0
        while True:
            self.throttle.check()
            total, items = self.papers(page=page, page_size=page_size, **filters)
            if not items:
                return
            for paper in items:
                yield paper
                got += 1
                if limit and got >= limit:
                    return
            if got >= total:
                return
            page += 1

    # ---- 详情 / 下载 --------------------------------------------------------
    def detail(self, paper_id: str, code: str) -> Dict[str, Any]:
        return self._call("GET", "getSecretPaperInfo",
                          params={"paperId": paper_id, "code": code}) or {}

    def share_config(self, paper_id: str, code: str) -> Dict[str, Any]:
        return self._call("GET", "getShareConfig",
                          params={"paperId": paper_id, "code": code}) or {}

    def download(self, url: str, dest: Path) -> int:
        """下载 PDF / 图片，返回字节数。已存在且非空则跳过。"""
        dest = Path(dest)
        if dest.exists() and dest.stat().st_size > 0:
            return dest.stat().st_size
        dest.parent.mkdir(parents=True, exist_ok=True)

        def once() -> Any:
            r = self.session.get(url, timeout=max(self.timeout, 60), stream=True)
            if r.status_code == 429:
                raise RiskStop("下载被限流（HTTP 429），已停止", kind="rate", code=429)
            if r.status_code >= 500:
                raise TransientError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r

        resp = self.throttle.call(once)
        tmp = dest.with_suffix(dest.suffix + ".part")
        size = 0
        with open(tmp, "wb") as fh:
            for chunk in resp.iter_content(1 << 16):
                if chunk:
                    fh.write(chunk)
                    size += len(chunk)
        os.replace(tmp, dest)
        return size


# ---- token 提取 -------------------------------------------------------------

def harvest_tokens(capdir: str | os.PathLike, prefer: str = "") -> Tuple[str, str]:
    """从抓包目录里找出最近的 ``AT`` 与 ``AX-UI``。

    目录可以是 ``probe/cap/<时间戳>``，也可以是上一级的 ``probe/cap``（自动取最新子目录）。
    """
    root = Path(capdir)
    if not root.exists():
        raise FileNotFoundError(f"抓包目录不存在：{root}")
    cands: List[Path] = []
    if (root / "flows").is_dir():
        cands.append(root)
    else:
        subs = sorted([p for p in root.iterdir() if p.is_dir() and (p / "flows").is_dir()],
                      key=lambda p: p.name, reverse=True)
        cands.extend(subs[:3])
    if not cands:
        raise FileNotFoundError(f"{root} 下没有 flows 目录")

    for cap in cands:
        best: Dict[str, Any] = {}
        for f in sorted((cap / "flows").glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            headers = data.get("request_headers") or {}
            token = headers.get("AT") or headers.get("AX-AT") or ""
            ui = headers.get("AX-UI") or ""
            if not token:
                continue
            score = 1 if prefer and prefer in data.get("url", "") else 0
            if score >= best.get("score", -1):
                best = {"token": token, "ui": ui, "score": score, "file": f.name}
        if best.get("token"):
            return str(best["token"]), str(best.get("ui") or "")
    raise ValueError("抓包文件里没有找到 AT / AX-UI（可能这次抓包里没有试卷库请求）")


def find_by_name(options: List[Dict[str, Any]], want: str,
                 code_key: str = "code", name_key: str = "name") -> str:
    """把「高三 / 12」这类输入解析成 code。找不到就原样返回。"""
    want = _clean(want)
    if not want:
        return ""
    for opt in options:
        if str(opt.get(code_key)) == want:
            return want
        if _clean(str(opt.get(name_key))) == want:
            return str(opt.get(code_key))
    for opt in options:
        if want and want in _clean(str(opt.get(name_key))):
            return str(opt.get(code_key))
    return want


def copy_capture_hint() -> str:
    """给用户的操作提示。"""
    return (
        "axToken 获取方式：手机装 mitmproxy 证书后跑 "
        "`probe\\run_capture.cmd --decrypt`，在 App 里点开「试卷库」，"
        "然后 `python zhixue_downloader.py library --harvest probe/cap` 自动提取。"
    )

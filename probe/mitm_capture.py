"""mitmproxy 抓包插件：把手机 App 的请求落成可回放的 JSON，重点标记「试卷库」候选接口。

用法（Windows，本机已 `pip install mitmproxy`）：

    # 1) 起一个代理，监听 8080，抓到的请求写到 probe/cap/
    mitmdump -p 8080 -s probe/mitm_capture.py --set capdir=probe/cap

    # 2) 手机 Wi-Fi 代理指向「本机 IP:8080」，浏览器打开 http://mitm.it 装证书

    # 3) 手机 App 里进「试卷库」，把每个筛选条件都点一遍、翻两页、点开一份卷
    # 4) 回电脑按 Ctrl+C 结束；probe/cap/ 下就是结果，把 index.jsonl 发我

可选参数：

    --set hostfilter=zhixue,zhixuebao     只留命中这些子串的域名（逗号分隔，默认 zhixue）
    --set keep_auth=false                不落 Cookie / Authorization / XToken（默认 true，便于回放）
    --set maxbody=262144                 单个响应体最多存多少字节
    --set quiet=false                    终端里是否打印每条命中的 URL

抓完的目录结构：

    probe/cap/20261209-173000/index.jsonl        每条请求一行（含候选打分、文件名）
    probe/cap/20261209-173000/flows/0001_GET_xxx.json
    probe/cap/20261209-173000/auth.json          登录相关头（keep_auth=true 时才有）
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Optional

try:  # mitmdump 里一定存在；单测/语法检查时不依赖
    from mitmproxy import ctx
except Exception:  # noqa: BLE001
    ctx = None  # type: ignore

# 命中这些词的路径，多半就是「试卷库/题库」相关接口
CANDIDATE_WORDS = (
    "paper",
    "tiku",
    "library",
    "exam",
    "query",
    "search",
    "list",
    "bank",
    "resource",
    "topic",
    "knowledge",
    "filter",
    "grade",
    "subject",
    "region",
    "province",
    "city",
    "chapter",
)

STATIC_EXT = (
    ".js",
    ".css",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".mp4",
    ".m3u8",
    ".apk",
)

# 这些头不改写就把账号交出去了，默认只在 auth.json 里留一份
SECRET_HEADERS = (
    "cookie",
    "authorization",
    "xtoken",
    "x-token",
    "token",
    "set-cookie",
    "proxy-authorization",
)

AUTH_URL_WORDS = ("login", "token", "auth", "session", "sso", "passport")

_counter = {"n": 0}


def _opt(name: str, default: Any) -> Any:
    if ctx is None:
        return default
    try:
        return getattr(ctx.options, name, default)
    except Exception:  # noqa: BLE001
        return default


def _safe_name(text: str, limit: int = 60) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_")
    return text[:limit] or "flow"


def _redact(headers: Dict[str, str], keep_auth: bool) -> Dict[str, str]:
    if keep_auth:
        return dict(headers)
    return {
        key: ("<redacted>" if key.lower() in SECRET_HEADERS else value)
        for key, value in headers.items()
    }


def _json_or_text(body: bytes, ctype: str, limit: int) -> Any:
    if not body:
        return None
    if len(body) > limit:
        return {"_truncated": True, "_size": len(body), "_head": body[:limit].decode("utf-8", "replace")}
    if "json" in (ctype or "") or body[:1] in (b"{", b"["):
        try:
            return json.loads(body.decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            pass
    return body.decode("utf-8", "replace")


def _score(url: str, body: Any) -> int:
    low = url.lower()
    score = 0
    for word in CANDIDATE_WORDS:
        if word in low:
            score += 2
    if isinstance(body, dict):
        keys = " ".join(str(key) for key in body)
        for word in ("paper", "subject", "grade", "region", "province"):
            if word in keys.lower():
                score += 1
        if isinstance(body.get("result"), dict) and "list" in body["result"]:
            score += 2
        if isinstance(body.get("result"), list):
            score += 1
    return score


class Capture:
    """把所有非静态请求写成可回放的 JSON，并按「像不像试卷库」打分排序。"""

    def __init__(self) -> None:
        self.capdir = ""
        self.flow_dir = ""
        self.index_path = ""
        self.hostfilter: List[str] = []
        self.keep_auth = True
        self.maxbody = 262144
        self.quiet = False
        self.auth: Dict[str, Any] = {}
        self.errors_path = ""
        self.tls_failures: List[str] = []
        self.flow_errors: List[str] = []

    def load(self, loader) -> None:  # mitmproxy 会调用
        loader.add_option("capdir", str, "probe/cap", "抓包输出目录")
        loader.add_option("hostfilter", str, "zhixue", "只保留域名含这些子串（逗号分隔）")
        loader.add_option("keep_auth", bool, True, "是否保留 Cookie/XToken")
        loader.add_option("maxbody", int, 262144, "响应体最大保存字节数")
        loader.add_option("quiet", bool, False, "是否不打印每条 URL")

    def running(self) -> None:
        self.capdir = str(_opt("capdir", "probe/cap"))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.flow_dir = os.path.join(self.capdir, stamp, "flows")
        os.makedirs(self.flow_dir, exist_ok=True)
        self.index_path = os.path.join(self.capdir, stamp, "index.jsonl")
        self.hostfilter = [
            part.strip().lower() for part in str(_opt("hostfilter", "zhixue")).split(",") if part.strip()
        ]
        self.keep_auth = bool(_opt("keep_auth", True))
        self.maxbody = int(_opt("maxbody", 262144))
        self.quiet = bool(_opt("quiet", False))
        self.errors_path = os.path.join(self.capdir, stamp, "errors.log")
        if ctx is not None:
            ctx.log.info(f"[zx] 抓包输出目录: {os.path.join(self.capdir, stamp)}")
            ctx.log.info(
                "[zx] 手机流量已接入（Wi-Fi 代理或 WireGuard），到 App「试卷库」把筛选条件逐个点一遍"
            )

    # ---- 请求 ----
    def request(self, flow) -> None:
        try:
            host = flow.request.pretty_host
            if self.hostfilter and not any(part in host.lower() for part in self.hostfilter):
                return
            if flow.request.path.lower().split("?")[0].endswith(STATIC_EXT):
                return
            lowered = flow.request.url.lower()
            if any(word in lowered for word in AUTH_URL_WORDS):
                self.auth.setdefault("urls", []).append(
                    {
                        "url": flow.request.url,
                        "headers": dict(flow.request.headers),
                        "body": flow.request.get_text(strict=False),
                    }
                )
        except Exception as exc:  # noqa: BLE001
            if ctx is not None:
                ctx.log.warn(f"[zx] request hook 出错: {exc}")

    # ---- 响应 ----
    def response(self, flow) -> None:
        try:
            self._dump(flow)
        except Exception as exc:  # noqa: BLE001
            if ctx is not None:
                ctx.log.warn(f"[zx] response hook 出错: {exc}")

    # ---- 连接级事件（以前这些完全没记录，出问题只能靠猜）----
    def _log_error(self, line: str) -> None:
        self.flow_errors.append(line)
        if not self.errors_path:
            return
        try:
            with open(self.errors_path, "a", encoding="utf-8") as handle:
                handle.write(time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n")
        except OSError:
            pass
        if ctx is not None:
            ctx.log.warn(f"[zx] {line}")

    def error(self, flow) -> None:
        """请求/响应在传输层失败（连接被重置、超时、上游断开）。"""
        try:
            err = getattr(flow, "error", None)
            msg = getattr(err, "msg", "") if err is not None else "unknown"
            self._log_error(f"FLOW ERROR {flow.request.method} {flow.request.url} -> {msg}")
        except Exception as exc:  # noqa: BLE001
            self._log_error(f"FLOW ERROR hook 出错: {exc}")

    def tls_failed_client(self, data) -> None:
        try:
            self.tls_failures.append(str(getattr(data, "conn", "")))
            self._log_error(f"TLS FAILED (client) {getattr(data, 'conn', '')}")
        except Exception as exc:  # noqa: BLE001
            self._log_error(f"tls_failed_client hook 出错: {exc}")

    def tls_failed_server(self, data) -> None:
        try:
            self.tls_failures.append(str(getattr(data, "conn", "")))
            self._log_error(f"TLS FAILED (server) {getattr(data, 'conn', '')}")
        except Exception as exc:  # noqa: BLE001
            self._log_error(f"tls_failed_server hook 出错: {exc}")

    def websocket_end(self, flow) -> None:
        try:
            self._log_error(f"WEBSOCKET END {flow.request.url}")
        except Exception:  # noqa: BLE001
            pass

    def done(self) -> None:
        if self.auth and self.keep_auth:
            path = os.path.join(os.path.dirname(self.index_path), "auth.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(self.auth, handle, ensure_ascii=False, indent=2)
            if ctx is not None:
                ctx.log.info(f"[zx] 登录头已单独存到 {path}（用完记得删）")
        if ctx is not None:
            ctx.log.info(
                f"[zx] 收尾：{_counter['n']} 条已落盘，"
                f"{len(self.flow_errors)} 条连接/传输异常"
                + (f"，详见 {self.errors_path}" if self.flow_errors else "")
            )

    def _dump(self, flow) -> None:
        request = flow.request
        host = request.pretty_host
        if self.hostfilter and not any(part in host.lower() for part in self.hostfilter):
            return
        path_only = request.path.lower().split("?")[0]
        if path_only.endswith(STATIC_EXT):
            return
        response = flow.response
        if response is None:
            return
        ctype = response.headers.get("content-type", "")
        if any(skip in ctype for skip in ("image/", "video/", "font/", "octet-stream")):
            return

        body = _json_or_text(response.get_content(strict=True) or b"", ctype, self.maxbody)
        score = _score(request.url, body)
        _counter["n"] += 1
        number = _counter["n"]
        name = f"{number:04d}_{request.method}_{_safe_name(path_only)}.json"
        record = {
            "seq": number,
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "method": request.method,
            "url": request.url,
            "status": response.status_code,
            "request_headers": _redact(dict(request.headers), self.keep_auth),
            "request_body": request.get_text(strict=False),
            "response_headers": _redact(dict(response.headers), self.keep_auth),
            "content_type": ctype,
            "response_body": body,
            "score": score,
        }
        with open(os.path.join(self.flow_dir, name), "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=2)
        with open(self.index_path, "a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "seq": number,
                        "method": request.method,
                        "url": request.url,
                        "status": response.status_code,
                        "ctype": ctype,
                        "score": score,
                        "file": f"flows/{name}",
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
        if not self.quiet and ctx is not None and score >= 4:
            ctx.log.info(f"[zx] ★{score:02d} {request.method} {request.url}")


addons = [Capture()]

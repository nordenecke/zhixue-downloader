"""从 .har（Chrome DevTools / HttpCanary / Stream 导出）里挑出「试卷库」候选接口。

比 mitmproxy 省事：不用装证书，适合 App 走 WebView、或者你手机上已经有抓包 App 的情况。

用法：

    # Chrome/Edge：F12 → Network → 操作一遍 → 右键「Save all as HAR with content」
    python probe/har_extract.py capture.har -o probe/cap/har

输出：
    <out>/index.jsonl     每条候选请求一行（含打分）
    <out>/flows/*.json    请求头 + 请求体 + 响应体（JSON 会被格式化）
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
from typing import Any, Dict, List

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
)

SKIP_TYPES = ("image/", "video/", "font/", "text/css", "javascript")


def _text(content: Dict[str, Any]) -> str:
    """HAR 的 content 可能是 text 或 base64。"""
    if not content:
        return ""
    if "text" in content and content["text"] is not None:
        text = content["text"]
        if content.get("encoding") == "base64":
            try:
                return base64.b64decode(text).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                return ""
        return text
    return ""


def _pretty(text: str, mime: str) -> Any:
    if not text:
        return None
    if "json" in (mime or "") or text[:1] in "{[":
        try:
            return json.loads(text)
        except Exception:  # noqa: BLE001
            pass
    return text[:200000]


def _score(url: str, body: Any) -> int:
    low = url.lower()
    score = sum(2 for word in CANDIDATE_WORDS if word in low)
    if isinstance(body, dict):
        dumped = json.dumps(body, ensure_ascii=False)[:4000].lower()
        score += sum(1 for word in ("paper", "subject", "grade", "region", "province") if word in dumped)
        if isinstance(body.get("result"), (list, dict)):
            score += 2
    return score


def extract(har_path: str, out_dir: str, hostfilter: List[str]) -> Dict[str, int]:
    with open(har_path, "r", encoding="utf-8") as handle:
        har = json.load(handle)
    entries = har.get("log", {}).get("entries", [])
    flow_dir = os.path.join(out_dir, "flows")
    os.makedirs(flow_dir, exist_ok=True)
    index_path = os.path.join(out_dir, "index.jsonl")
    kept = 0
    total = 0
    with open(index_path, "w", encoding="utf-8") as index:
        for entry in entries:
            total += 1
            request = entry.get("request", {})
            response = entry.get("response", {})
            url = request.get("url", "")
            host = re.sub(r"^https?://([^/]+).*$", r"\1", url).lower()
            if hostfilter and not any(part in host for part in hostfilter):
                continue
            mime = response.get("content", {}).get("mimeType", "")
            if any(skip in mime for skip in SKIP_TYPES):
                continue
            if url.lower().split("?")[0].endswith((".js", ".css", ".png", ".jpg", ".svg", ".woff2")):
                continue
            body = _pretty(_text(response.get("content", {})), mime)
            score = _score(url, body)
            kept += 1
            name = f"{kept:04d}_{request.get('method', 'GET')}_{re.sub(r'[^A-Za-z0-9]+', '_', url.split('?')[0])[:70]}.json"
            with open(os.path.join(flow_dir, name), "w", encoding="utf-8") as handle:
                json.dump(
                    {
                        "url": url,
                        "method": request.get("method"),
                        "status": response.get("status"),
                        "request_headers": {
                            item["name"]: item["value"] for item in request.get("headers", [])
                        },
                        "request_body": (request.get("postData") or {}).get("text"),
                        "response_headers": {
                            item["name"]: item["value"] for item in response.get("headers", [])
                        },
                        "response_body": body,
                        "score": score,
                    },
                    handle,
                    ensure_ascii=False,
                    indent=2,
                )
            index.write(
                json.dumps(
                    {
                        "seq": kept,
                        "method": request.get("method"),
                        "url": url,
                        "status": response.get("status"),
                        "score": score,
                        "file": f"flows/{name}",
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    return {"total": total, "kept": kept}


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从 HAR 提取试卷库候选接口")
    parser.add_argument("har", help="HAR 文件路径")
    parser.add_argument("-o", "--out", default="probe/cap/har", help="输出目录")
    parser.add_argument("--host", default="zhixue", help="只看域名含这些子串（逗号分隔）")
    args = parser.parse_args(argv)
    hostfilter = [part.strip().lower() for part in args.host.split(",") if part.strip()]
    stats = extract(args.har, args.out, hostfilter)
    print(f"共 {stats['total']} 条，保留 {stats['kept']} 条 → {os.path.join(args.out, 'index.jsonl')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

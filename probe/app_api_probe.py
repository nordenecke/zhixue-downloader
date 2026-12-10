"""用 App 抓包里拿到的 JWT 直接调 App 接口，找「试卷库」。

App 的 token 与网页 XToken 不是一回事：
  POST https://www.zhixue.com/container/app/login/casLogin  -> {"token": "<JWT>"}
JWT payload: {"uid": "<40位hex>", "exp": ..., "iat": ...}

用法:
    python probe/app_api_probe.py --cap probe/cap/20261209-215215
    python probe/app_api_probe.py --token eyJ0eXAi...
"""

from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "probe" / "app_api"

UA = "okhttp/3.12.12"

ENDPOINTS = [
    ("www_menu_new", "GET", "https://www.zhixue.com/apppocket/app/common/getNewMenuList", {}),
    ("www_module_list", "GET", "https://www.zhixue.com/container/app/common/getModuleList", {}),
    ("www_entry_cfg", "GET", "https://www.zhixue.com/container/app/config/getEntryConfig", {}),
    ("www_entry_cfg_parent", "GET", "https://www.zhixue.com/container/app/config/getParentAppEntryConfig", {}),
    ("app_home_menu_report", "GET", "https://app.zhixue.com/study/home/menu", {"tag": "STU_APP_REPORT"}),
    ("app_home_menu_sobot", "GET", "https://app.zhixue.com/study/home/menu", {"tag": "STU_ZXB_SOBOT"}),
    ("app_home_menu_parent", "GET", "https://app.zhixue.com/study/home/menu", {"tag": "PAR_COMPANION_STUDY"}),
]


def find_token(capdir: Path) -> str | None:
    pat = re.compile(r"token(?:=|\\u003d|%3D)(eyJ[A-Za-z0-9._\-]+)")
    for f in sorted(capdir.glob("flows/*.json")):
        txt = f.read_text(encoding="utf-8", errors="replace")
        for cand in (txt, txt.replace("\\\\u003d", "=").replace("\\u003d", "=")):
            m = pat.search(cand)
            if m:
                return m.group(1)
    return None


def jwt_payload(tok: str) -> dict:
    body = tok.split(".")[1]
    body += "=" * (-len(body) % 4)
    return json.loads(base64.urlsafe_b64decode(body))


def call(name: str, method: str, url: str, params: dict, token: str) -> dict:
    p = dict(params)
    p["token"] = token
    sess = requests.Session()
    sess.headers.update({"User-Agent": UA, "Accept": "application/json"})
    try:
        r = sess.request(method, url, params=p, timeout=25)
    except Exception as exc:  # noqa: BLE001
        return {"name": name, "url": url, "error": str(exc)}
    txt = r.text
    item = {
        "name": name,
        "url": r.url.replace(token, "<JWT>"),
        "status": r.status_code,
        "len": len(txt),
        "ctype": r.headers.get("Content-Type", ""),
    }
    try:
        item["json"] = r.json()
    except Exception:  # noqa: BLE001
        item["text"] = txt[:800]
    return item


def scan_hits(obj, path: str = "") -> list[str]:
    """在返回里找和试卷库相关的 key/path。"""
    hits: list[str] = []
    keys = ("paper", "tiku", "library", "exam", "question", "shijuan", "试卷")
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = f"{path}.{k}" if path else str(k)
            if any(word in str(k).lower() for word in keys):
                hits.append(p)
            hits += scan_hits(v, p)
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:200]):
            hits += scan_hits(v, f"{path}[{i}]")
    return hits


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="用 App JWT 试探智学网 App 接口")
    ap.add_argument("--cap", default=None, help="抓包目录（自动从中提取 JWT）")
    ap.add_argument("--token", default=None)
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    token = args.token
    if not token and args.cap:
        token = find_token(Path(args.cap))
    if not token:
        print("没找到 token：用 --token 或 --cap <抓包目录>")
        return 2

    try:
        pl = jwt_payload(token)
        exp = int(pl.get("exp", 0))
        print(f"JWT uid={pl.get('uid')} exp={time.strftime('%Y-%m-%d %H:%M', time.localtime(exp))}"
              f"（{'已过期' if exp < time.time() else '有效'}）")
    except Exception as exc:  # noqa: BLE001
        print(f"JWT 解析失败：{exc}")

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    allhits: list[str] = []
    for name, method, url, params in ENDPOINTS:
        item = call(name, method, url, params, token)
        print(f"\n=== {name}  {item.get('status')}  {item.get('len')}B  {item.get('ctype','')}")
        if item.get("error"):
            print("   ", item["error"])
            continue
        if "json" in item:
            (outdir / f"{name}.json").write_text(
                json.dumps(item["json"], ensure_ascii=False, indent=1), encoding="utf-8"
            )
            hits = sorted(set(scan_hits(item["json"])))
            allhits += hits
            print("    命中:", hits[:8] if hits else "（无 paper/tiku 类字段）")
        else:
            print("    非 JSON:", item.get("text", "")[:200])

    if allhits:
        (outdir / "hits.txt").write_text("\n".join(sorted(set(allhits))), encoding="utf-8")
        print(f"\n共 {len(set(allhits))} 条相关字段，见 {outdir / 'hits.txt'}")
    print(f"\n原始返回已存到 {outdir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

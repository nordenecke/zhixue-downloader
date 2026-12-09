"""token 获取链路排查：先判断会话是否真的已登录，再试各种 getToken 变体。

需 danger-full-access（启动本机 Chrome 读 Cookie）。
"""
import json
import sys
import time
import uuid
import hashlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests
import urllib3

from zx.chrome import cdp_get_cookies, default_profile_dir, find_browser, launch_chrome, wait_for_debug_port

urllib3.disable_warnings()
PROFILE = default_profile_dir()
URL = "https://www.zhixue.com/htm-vessel/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
CACHE = Path(__file__).resolve().parent.parent / "out" / "cookies.json"


def grab_cookies():
    if CACHE.exists():
        data = json.loads(CACHE.read_text(encoding="utf-8"))
        if time.time() - data.get("_at", 0) < 600:
            print("复用缓存的 Cookie")
            return data["cookies"]
    exe, name = find_browser()
    print(f"启动 {name}…")
    process, port = launch_chrome(PROFILE, None, URL, headless=False)
    try:
        if not wait_for_debug_port(port, 30):
            raise RuntimeError("调试端口没起来")
        time.sleep(3)
        cookies = cdp_get_cookies(port)
    finally:
        try:
            process.terminate()
        except Exception:  # noqa: BLE001
            pass
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps({"_at": time.time(), "cookies": cookies}, ensure_ascii=False), encoding="utf-8")
    return cookies


def cookie_header(cookies):
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if v)


def auth_headers():
    guid = str(uuid.uuid4())
    stamp = str(int(time.time() * 1000))
    digest = hashlib.md5((guid + stamp + "7a1c4f9e2b8d3a6f").encode()).hexdigest()
    return {"authbizcode": "0001", "authguid": guid, "authtimestamp": stamp, "authtoken": digest}


def show(tag, r):
    try:
        data = r.json()
    except Exception:  # noqa: BLE001
        print(f"  {tag}: {r.status_code} 非 JSON {r.text[:120]}")
        return None
    result = data.get("result")
    token = result.get("token") if isinstance(result, dict) else result
    print(f"  {tag}: {r.status_code} errorCode={data.get('errorCode')} result={str(result)[:60]!r}")
    return token


def main():
    cookies = grab_cookies()
    print(f"Cookie {len(cookies)} 个")
    ck = cookie_header(cookies)
    base = {"User-Agent": UA, "Cookie": ck, "Accept": "application/json, text/plain, */*"}
    s = requests.Session()
    s.verify = False

    print("\n[1] 会话是否已登录")
    r = s.get("https://www.zhixue.com/container/getCurrentUser", headers=base, timeout=20)
    show("getCurrentUser", r)
    print("     body:", r.text[:200])

    print("\n[2] getToken 变体")
    variants = [
        ("裸 GET", "https://www.zhixue.com/container/app/token/getToken", {}, None),
        ("带 appName", "https://www.zhixue.com/container/app/token/getToken",
         {"appName": "com.iflytek.zxzy.web.zx.stu", "sec-ch-ua-platform": '"Windows"'}, None),
        ("带 auth 头", "https://www.zhixue.com/container/app/token/getToken", auth_headers(), None),
        ("带 Referer", "https://www.zhixue.com/container/app/token/getToken",
         {"Referer": "https://www.zhixue.com/htm-vessel/"}, None),
        ("全带", "https://www.zhixue.com/container/app/token/getToken",
         {**auth_headers(), "Referer": "https://www.zhixue.com/htm-vessel/",
          "appName": "com.iflytek.zxzy.web.zx.stu"}, None),
        ("POST", "https://www.zhixue.com/container/app/token/getToken",
         {"Content-Type": "application/json"}, {}),
    ]
    token = None
    for tag, url, extra, body in variants:
        h = {**base, **extra}
        try:
            r = s.post(url, headers=h, json=body, timeout=20) if body is not None else s.get(url, headers=h, timeout=20)
            t = show(tag, r)
            if t and not token:
                token = t
        except Exception as exc:  # noqa: BLE001
            print(f"  {tag}: 异常 {exc}")

    print("\n[3] 其他候选接口")
    for path in ("/container/app/token", "/container/token", "/middleweb/getToken",
                 "/api/v1/token", "/container/app/user/token"):
        try:
            r = s.get("https://www.zhixue.com" + path, headers=base, timeout=15)
            print(f"  {path}: {r.status_code} {r.text[:100]}")
        except Exception as exc:  # noqa: BLE001
            print(f"  {path}: {exc}")

    if token:
        print(f"\n[4] 用 token 验证：{token[:40]}…")
        h2 = {**base, "sucUserToken": token, "Authorization": token}
        r = s.get(f"https://www.zhixue.com/container/app/checkToken?token={token}", headers=h2, timeout=20)
        print("  checkToken:", r.text[:150])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

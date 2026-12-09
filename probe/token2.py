"""验证新版 token 获取链路：/container/app/token/getToken + /container/getCurrentUser。

用法（需 danger-full-access，因为要启动本机 Chrome）：
    python probe/token2.py
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests
import urllib3

from zx.chrome import cdp_get_cookies, default_profile_dir, find_browser, launch_chrome, wait_for_debug_port

urllib3.disable_warnings()

PROFILE = default_profile_dir()
URL = "https://www.zhixue.com/htm-vessel/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"


def cookies_header(cookies):
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if v)


def try_token(cookies):
    s = requests.Session()
    s.verify = False
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*", "Cookie": cookies_header(cookies)}
    for path in ("/container/app/token/getToken", "/middleweb/newToken"):
        try:
            r = s.get("https://www.zhixue.com" + path, headers=h, timeout=20)
            data = r.json()
        except Exception as exc:  # noqa: BLE001
            print(f"  {path}: 请求失败 {exc}")
            continue
        result = data.get("result")
        token = result.get("token") if isinstance(result, dict) else result
        print(f"  {path}: code={data.get('errorCode')} msg={data.get('errorMessage')!r} token={'有' if token else '无'} ({str(token)[:24]}…)")
        if token:
            return token, data
    return None, None


def main():
    exe, name = find_browser()
    print(f"浏览器：{name} {exe}")
    print(f"配置目录：{PROFILE}（存在={PROFILE.exists()}）")
    process, port = launch_chrome(PROFILE, None, URL, headless=False)
    print(f"已启动，pid={process.pid} port={port}")
    if not wait_for_debug_port(port, 30):
        print("调试端口没起来")
        return 1
    time.sleep(3)
    cookies = cdp_get_cookies(port)
    print(f"Cookie 数量：{len(cookies)}")
    for k, v in cookies.items():
        print(f"  {k}: {len(v)} 位  {v[:10]}…")
    if not cookies:
        print("没有 Cookie，需要先登录")
        return 1

    token, _ = try_token(cookies)
    if not token:
        return 1

    s = requests.Session()
    s.verify = False
    h = {"User-Agent": UA, "Cookie": cookies_header(cookies), "Token": token}
    r = s.get("https://www.zhixue.com/container/getCurrentUser", headers=h, timeout=20)
    print("getCurrentUser:", r.status_code, r.text[:300])
    r2 = s.get(f"https://www.zhixue.com/container/app/checkToken?token={token}", headers=h, timeout=20)
    print("checkToken:", r2.status_code, r2.text[:200])

    # 用 token 直接打作业接口，验证可用性
    r3 = s.post(
        "https://mhw.zhixue.com/hw/answer/homework/subjects",
        json={"base": {"appId": "APP"}, "params": {}},
        headers={
            "User-Agent": UA,
            "Content-Type": "application/json",
            "sucUserToken": token,
            "Authorization": token,
            "Origin": "https://mhw.zhixue.com",
            "Referer": "https://mhw.zhixue.com/zhixuestudent/views/homeworkReport/homework-report.html",
        },
        timeout=20,
    )
    print("subjects:", r3.status_code, r3.text[:200])
    try:
        process.terminate()
    except Exception:  # noqa: BLE001
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

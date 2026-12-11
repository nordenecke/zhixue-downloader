"""盯着专用 Chrome 窗口：每 3 秒读一次 cookie，看登录态到底有没有落到 profile 里。

用法：python probe/watch_login.py [秒数]
输出：out/loginwatch.log（同时打印到 stdout）
"""

from __future__ import annotations

import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zx import chrome  # noqa: E402
from zx.api import fetch_current_user  # noqa: E402

LOG = Path("out/loginwatch.log")


def say(text: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {text}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def main() -> int:
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    LOG.write_text("", encoding="utf-8")
    profile = chrome.default_profile_dir()
    say(f"用 profile：{profile}")
    proc, port = chrome.launch_chrome(profile, headless=False)
    say(f"Chrome 已启动 pid={proc.pid} 调试端口={port}")
    say("请在这个 Chrome 窗口里登录智学网；我会每 3 秒检查一次 cookie")
    deadline = time.time() + seconds
    last_keys = None
    while time.time() < deadline:
        try:
            cookies = chrome.cdp_get_cookies(port)
        except Exception as exc:  # noqa: BLE001
            say(f"读 cookie 失败：{exc}")
            time.sleep(3)
            continue
        keys = ",".join(sorted(cookies))
        if keys != last_keys:
            say(f"cookie 变化：{keys}")
            last_keys = keys
        if cookies.get("ui") and cookies.get("tlsysSessionId"):
            user = fetch_current_user(cookies)
            say(f"已出现 ui / tlsysSessionId → getCurrentUser = {user}")
            if user:
                say("登录态可用，结束观察")
                break
        time.sleep(3)
    say("观察结束（浏览器保持打开，可手动关闭）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

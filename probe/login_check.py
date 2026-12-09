"""登录态实测：清理残留浏览器 → 用专用配置目录无头启动 → 读 Cookie → 查用户 → 换 token → 验接口。

需 danger-full-access。
"""
import json
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zx import chrome
from zx.api import ZhixueClient, fetch_current_user, fetch_xtoken

PROFILE = chrome.default_profile_dir()


def kill_leftovers():
    """结束使用本工具专用配置目录的 chrome 进程树。"""
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
        "Where-Object { $_.CommandLine -like '*zhixue-downloader*' } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; $_.ProcessId }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=60,
        )
        killed = [x for x in out.stdout.split() if x.strip().isdigit()]
        print(f"清理残留浏览器进程：{len(killed)} 个 {killed}")
    except Exception as exc:  # noqa: BLE001
        print(f"清理残留进程失败（可忽略）：{exc}")
    time.sleep(1.5)


def main() -> int:
    kill_leftovers()
    print(f"配置目录：{PROFILE}  锁状态：{'占用' if (PROFILE / 'SingletonLock').exists() else '空闲'}")

    process, port = chrome.launch_chrome(PROFILE, headless=True)
    print(f"无头浏览器已启动，端口 {port}")
    try:
        time.sleep(2.0)
        cookies = chrome.cdp_get_cookies(port)
        print(f"Cookie {len(cookies)} 个：{sorted(cookies)}")
        user = fetch_current_user(cookies)
        print(f"当前登录用户：{user}")
        if not user:
            print("\n结论：该配置目录当前**未登录**（或会话已过期）。需要人工在窗口里登录一次。")
            return 2
        token = fetch_xtoken(cookies=cookies)
        print(f"token：{token[:48]}…（长度 {len(token)}）")
        client = ZhixueClient(token, str(user.get("id") or ""))
        print(f"checkToken：{'通过' if client.check_token() else '失败'}")
        subjects = client.subjects()
        print(f"作业科目：{[(s.get('subjectCode'), s.get('subjectName')) for s in subjects]}")
        years = [y for y in client.academic_years() if y.name.startswith("2026")]
        exams = list(client.exams(years))
        print(f"2026 学年考试：{len(exams)} 场")
        for exam in exams[:3]:
            print(f"  - {exam.get('examCreateDateTime')} {exam.get('examName')}")
        return 0
    finally:
        chrome.kill_browser(process)


if __name__ == "__main__":
    raise SystemExit(main())

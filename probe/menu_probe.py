"""读用户菜单，找出「试卷库」入口与地址。

用法：python probe/menu_probe.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402
import urllib3  # noqa: E402

from zx.chrome import cdp_get_cookies, default_profile_dir, kill_browser, launch_chrome  # noqa: E402

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

BASE = "https://www.zhixue.com"


def main() -> int:
    profile = default_profile_dir()
    process, port = launch_chrome(profile, headless=True, url="about:blank")
    try:
        cookies = cdp_get_cookies(port, "https://www.zhixue.com")
    finally:
        kill_browser(process)
    print(f"cookies: {sorted(cookies)}")
    Path("out").mkdir(exist_ok=True)
    (Path("out") / "cookies_probe.json").write_text(json.dumps(cookies, ensure_ascii=False), encoding="utf-8")

    s = requests.Session()
    s.cookies.update(cookies)
    s.headers.update(
        {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
            "Referer": "https://www.zhixue.com/htm-vessel/",
        }
    )
    for path in [
        "/container/commonModule/commonhead/getMenu/",
        "/container/getCurrentUser",
    ]:
        try:
            r = s.get(BASE + path, timeout=20, verify=False)
            print(f"\n=== {path} -> {r.status_code} len={len(r.text)}")
            print(r.text[:2500])
        except Exception as exc:  # noqa: BLE001
            print(f"{path} 失败：{exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

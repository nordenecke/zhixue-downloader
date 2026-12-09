"""探测试卷库可能所在的地址：移动端 / H5 / 资源中心。

用法：python probe/host_probe.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402
import urllib3  # noqa: E402

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

UA_PC = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
UA_M = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

CANDIDATES = [
    "https://m.zhixue.com/",
    "https://api.zhixue.com/",
    "https://www.zhixue.com/paper-library/",
    "https://www.zhixue.com/paperLibrary/",
    "https://www.zhixue.com/library/",
    "https://www.zhixue.com/resource/",
    "https://www.zhixue.com/exam-library/",
    "https://www.zhixue.com/paper/",
    "https://www.zhixue.com/zxlib/",
    "https://www.zhixue.com/tiku/",
    "https://resource.zhixue.com/",
    "https://paper.zhixue.com/",
    "https://tiku.zhixue.com/",
]


def main() -> int:
    cookies_path = Path("out/cookies_probe.json")
    cookies = json.loads(cookies_path.read_text(encoding="utf-8")) if cookies_path.exists() else {}
    s = requests.Session()
    s.cookies.update(cookies)
    for url in CANDIDATES:
        for ua_name, ua in (("pc", UA_PC), ("m", UA_M)):
            try:
                r = s.get(url, timeout=15, verify=False, allow_redirects=True, headers={"User-Agent": ua})
                title = ""
                text = r.text
                low = text.lower()
                if "<title>" in low:
                    title = text[low.index("<title>") + 7 : low.index("</title>")]
                body_head = " ".join(text.split())[:160]
                print(f"{r.status_code} {url} [{ua_name}] -> {r.url} len={len(text)} title={title!r}")
                print(f"    {body_head}")
            except Exception as exc:  # noqa: BLE001
                print(f"ERR {url} [{ua_name}] {type(exc).__name__}: {str(exc)[:120]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

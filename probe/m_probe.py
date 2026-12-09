"""抓 m.zhixue.com 的前端壳与 JS，搜「试卷库」相关字样和接口路径。

用法：python probe/m_probe.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import requests  # noqa: E402
import urllib3  # noqa: E402

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

UA_M = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
KEYWORDS = ["试卷库", "真题", "模拟卷", "paperLibrary", "paper/list", "resource", "题库", "年份", "地区"]


def main() -> int:
    s = requests.Session()
    s.headers.update({"User-Agent": UA_M})
    r = s.get("https://m.zhixue.com/", timeout=20, verify=False)
    html = r.text
    out = Path("out")
    out.mkdir(exist_ok=True)
    (out / "m_index.html").write_text(html, encoding="utf-8")
    print(f"index: {r.status_code} len={len(html)}")
    print(html[:1200])

    assets = re.findall(r'(?:src|href)="([^"]+\.(?:js|css))"', html)
    print("\nassets:", assets)
    for asset in assets:
        url = asset if asset.startswith("http") else "https://m.zhixue.com" + ("" if asset.startswith("/") else "/") + asset
        try:
            ar = s.get(url, timeout=30, verify=False)
        except Exception as exc:  # noqa: BLE001
            print(f"  {url} 失败 {exc}")
            continue
        text = ar.text
        name = url.rsplit("/", 1)[-1]
        (out / f"asset_{name}").write_text(text, encoding="utf-8")
        hits = {kw: text.count(kw) for kw in KEYWORDS if kw in text}
        print(f"  {name}: {ar.status_code} len={len(text)} hits={hits}")
        for kw in ("试卷库", "paper/list", "paperLibrary"):
            for m in list(re.finditer(re.escape(kw), text))[:2]:
                start = max(0, m.start() - 160)
                print(f"     …{text[start:m.end() + 200]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

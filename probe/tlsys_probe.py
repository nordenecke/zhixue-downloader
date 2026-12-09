"""在旧版 App H5（tlsysapp）里找「试卷库」页面与接口。

用法：python probe/tlsys_probe.py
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
KEYS = ["试卷库", "真题", "模拟", "paperLibrary", "paper", "题库", "地区", "年份"]


def get(s, url: str) -> str:
    try:
        r = s.get(url, timeout=30, verify=False)
        return r.text
    except Exception as exc:  # noqa: BLE001
        print(f"  ! {url} {exc}")
        return ""


def main() -> int:
    s = requests.Session()
    s.headers.update({"User-Agent": UA_M, "Referer": "https://www.zhixue.com/"})
    html = get(s, "https://www.zhixue.com/tlsysapp/")
    out = Path("out")
    out.mkdir(exist_ok=True)
    (out / "tlsys_index.html").write_text(html, encoding="utf-8")
    print("index len:", len(html))
    srcs = re.findall(r'(?:src|href)="([^"]+)"', html)
    print("assets:", srcs[:20])
    for src in srcs:
        if not src.endswith(".js"):
            continue
        url = src if src.startswith("http") else ("https:" + src if src.startswith("//") else "https://www.zhixue.com/tlsysapp/" + src.lstrip("/"))
        text = get(s, url)
        if not text:
            continue
        name = url.rsplit("/", 1)[-1].split("?")[0]
        (out / f"tlsys_{name}").write_text(text, encoding="utf-8")
        hits = {k: text.count(k) for k in KEYS if k in text}
        print(f"  {name} len={len(text)} hits={hits}")
        if "试卷库" in text:
            for m in list(re.finditer("试卷库", text))[:3]:
                print("     …", text[max(0, m.start() - 200) : m.end() + 260].replace("\n", " "))
    return 0


if __name__ == "__main__":
    sys.exit(main())

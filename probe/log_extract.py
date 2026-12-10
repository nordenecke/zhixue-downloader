"""从 adb logcat 导出的日志里提取智学网 App 的接口地址。

用法：
    python probe/log_extract.py probe/logcat_20261210-093000.txt

做的事：
1. 找出所有 http(s) URL，只留 zhixue / zzclass / cycore 域名，去重；
2. 单独列出含 request= / request fail= / response.code 的行（App 自己的网络日志）；
3. 结果写到 <日志名>_urls.txt，同时在终端打印摘要。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

URL_RE = re.compile(r"https?://[^\s\"'<>\]\)，,；;]+")
KEY_RE = re.compile(r"(request\s*=|request fail=|response\.code|LoginType|onLoginFail)", re.I)
KEEP_HOSTS = ("zhixue", "zzclass", "cycore")


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    src = Path(argv[1])
    if not src.exists():
        print(f"文件不存在：{src}")
        return 1

    text = src.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    print(f"日志行数：{len(lines)}")

    urls, seen = [], set()
    for m in URL_RE.finditer(text):
        url = m.group(0).rstrip(".,;")
        host = url.split("/")[2].lower()
        if not any(h in host for h in KEEP_HOSTS):
            continue
        key = url.split("?")[0]
        if key in seen:
            continue
        seen.add(key)
        urls.append(url)

    print(f"命中智学相关接口：{len(urls)} 个（已按路径去重）")
    for u in urls:
        print("  " + u[:150])

    hits = [ln for ln in lines if KEY_RE.search(ln)]
    print(f"\nApp 网络日志行：{len(hits)}")
    for ln in hits[:40]:
        print("  " + ln.strip()[:180])
    if len(hits) > 40:
        print(f"  …另有 {len(hits) - 40} 行")

    out = src.with_name(src.stem + "_urls.txt")
    body = ["# 接口地址"] + urls + ["", "# App 网络日志"] + hits
    out.write_text("\n".join(body) + "\n", encoding="utf-8")
    print(f"\n已写出：{out}")

    if not urls and not hits:
        print(
            "\n没找到智学相关内容。可能原因：\n"
            "  · App 是 release 包，关闭了 logcat 输出（只有自己的 appRunLog）\n"
            "  · 抓的时候没连上设备 / 没操作 App\n"
            "  · 建议改用代理抓 · 或确认包名：adb shell pm list packages | findstr iflytek"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

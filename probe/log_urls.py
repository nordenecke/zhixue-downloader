"""从抓包目录里挖出 App 自己上报的接口清单。

智学网 App 会把自己的网络请求 URL 明文写进「运行日志」，再通过
    http://log.zhixue.com:9120/httpLog/appRunLog/batchCreate
上传。这条通道是 HTTP、走系统代理，不需要给它解密 HTTPS —— 所以只要抓到这个
日志请求，就能读到 App 真实调用过哪些接口（哪怕 App 的网络栈绕过了代理）。

用法:
    python probe/log_urls.py probe/cap/20261209-215215
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

URL_RE = re.compile(r"https?://[^\s\"'<>]+")
TOKEN_RE = re.compile(r"(token=|token\\u003d)([A-Za-z0-9._\-]{20,})")


def iter_log_items(capdir: Path):
    for f in sorted(capdir.glob("flows/*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            continue
        body = d.get("request_body")
        if not isinstance(body, str):
            continue
        text = body
        for _ in range(2):
            try:
                parsed = json.loads(text)
            except Exception:  # noqa: BLE001
                break
            if isinstance(parsed, list):
                for item in parsed:
                    if isinstance(item, dict) and item.get("message"):
                        yield item["message"]
                break
            if isinstance(parsed, str):
                text = parsed
                continue
            break


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    if not args:
        print(__doc__)
        return 2
    capdir = Path(args[0])
    if not capdir.exists():
        print(f"目录不存在：{capdir}")
        return 2

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    msgs = list(iter_log_items(capdir))
    urls: dict[str, set[str]] = {}
    tokens: set[str] = set()
    for m in msgs:
        for u in URL_RE.findall(m):
            u = u.rstrip("）)，,。;；")
            clean = TOKEN_RE.sub(r"\1<JWT>", u)
            path = re.sub(r"^(https?://[^/]+)", "", clean) or "/"
            urls.setdefault(clean.split("?")[0], set()).add(path)
        for m2 in TOKEN_RE.finditer(m):
            tokens.add(m2.group(2))

    print(f"目录: {capdir}")
    print(f"日志条数: {len(msgs)}   不同接口: {len(urls)}\n")
    out = []
    for base in sorted(urls):
        print(" ", base)
        out.append(base)
        for p in sorted(urls[base]):
            out.append("    " + p)

    if tokens:
        print(f"\n发现 {len(tokens)} 个 JWT（App token，和网页 XToken 不通用）")
        for t in list(tokens)[:1]:
            import base64

            try:
                body = t.split(".")[1]
                body += "=" * (-len(body) % 4)
                pl = json.loads(base64.urlsafe_b64decode(body))
                import time

                print(f"  uid={pl.get('uid')} exp={time.strftime('%Y-%m-%d %H:%M', time.localtime(int(pl.get('exp', 0))))}")
            except Exception:  # noqa: BLE001
                pass
        (capdir / "app_token.txt").write_text("\n".join(sorted(tokens)), encoding="utf-8")
        print(f"  已存到 {capdir / 'app_token.txt'}（用它跑 probe/app_api_probe.py --token ...）")

    (capdir / "urls.txt").write_text("\n".join(out), encoding="utf-8")
    print(f"\n清单已存到 {capdir / 'urls.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

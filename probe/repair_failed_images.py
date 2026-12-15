"""把历史导出中无法下载的远程图片（平台 OSS 403/归档）降级为显式缺失说明。

对每个 report.json：
1. 找出仍残留的远程 URL（fmt.collect_payload_image_urls，排除已记录在 imageFailures 的）；
2. 并发 HEAD/GET 探测每个 URL，记录真实失败原因（如 HTTP 403 InvalidObjectState）；
3. 将 markdown / json 中失效图片引用替换为「（图片无法下载：…）」并在 JSON 写入 imageFailures。

用法: python probe/repair_failed_images.py [root]
"""
import glob
import io
import json
import os
import re
import sys
import time

sys.path.insert(0, ".")
sys.stdout.reconfigure(encoding="utf-8")

from concurrent.futures import ThreadPoolExecutor  # noqa: E402

import requests  # noqa: E402

from zx import formats as fmt  # noqa: E402

root = sys.argv[1] if len(sys.argv) > 1 else "out/full_export"

all_json = sorted(glob.glob(os.path.join(root, "**", "report.json"), recursive=True))
payloads = {}
residual = {}
for jp in all_json:
    d = json.load(io.open(jp, encoding="utf-8"))
    payloads[jp] = d
    known = {x.get("url") for x in (d.get("imageFailures") or []) if isinstance(x, dict)}
    for u in fmt.collect_payload_image_urls(d):
        if u not in known:
            residual.setdefault(u, []).append(jp)

print("report.json:", len(all_json), "| 含残留 URL 的报告:", len({p for v in residual.values() for p in v}), "| 唯一 URL:", len(residual))

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0 zhixue-downloader"})


def probe(url):
    for attempt in range(3):
        try:
            r = SESSION.get(url, timeout=20, stream=True)
            code = r.status_code
            body = r.raw.read(4096) if code >= 400 else b""
            r.close()
            if code == 200:
                return url, "HTTP 200"
            text = body.decode("utf-8", "replace")
            m = re.search(r"<Code>([^<]+)</Code>", text)
            oss = m.group(1) if m else ""
            return url, f"HTTP {code}" + (f" {oss}" if oss else "")
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__}: {exc}"
            time.sleep(0.5 * (attempt + 1))
    return url, "请求失败：" + err


t0 = time.time()
reasons = {}
with ThreadPoolExecutor(max_workers=12) as pool:
    for i, (url, reason) in enumerate(pool.map(probe, list(residual)), 1):
        reasons[url] = reason
        if i % 300 == 0:
            print(f"  probed {i}/{len(residual)}  {time.time()-t0:.0f}s")
print(f"probed {len(reasons)} urls in {time.time()-t0:.0f}s")
import collections  # noqa: E402

print("reasons:", dict(collections.Counter(reasons.values())))

REASON_NOTE = {
    "HTTP 403 InvalidObjectState": "平台 OSS 返回 403 InvalidObjectState（原图已归档/冷存储，暂不可下载）",
    "HTTP 403 AccessDenied": "平台 OSS 返回 403 AccessDenied（链接已被平台回收）",
    "HTTP 404 NoSuchKey": "平台对象已不存在（404）",
}

changed = 0
for jp, d in payloads.items():
    known = {x.get("url") for x in (d.get("imageFailures") or []) if isinstance(x, dict)}
    mine = [u for u in fmt.collect_payload_image_urls(d) if u not in known]
    if not mine:
        continue
    folder = os.path.dirname(jp)
    md_path = os.path.join(folder, "report.md")
    md = io.open(md_path, encoding="utf-8").read() if os.path.isfile(md_path) else (d.get("markdown") or "")
    failed = {u: REASON_NOTE.get(reasons.get(u, ""), reasons.get(u, "未知原因")) for u in mine}
    md = fmt.replace_failed_images(md, failed)
    d["imageFailures"] = (d.get("imageFailures") or []) + [{"url": u, "reason": r} for u, r in failed.items()]
    d["markdown"] = md
    with io.open(jp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(d, ensure_ascii=False, indent=2))
    with io.open(md_path, "w", encoding="utf-8") as fh:
        fh.write(md)
    changed += 1
print("repaired reports:", changed)

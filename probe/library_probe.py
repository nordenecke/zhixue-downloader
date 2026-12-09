"""抓智学网的 JS 资源清单与 XHR，定位「试卷库」相关接口。

用法：python probe/library_probe.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import websocket  # noqa: E402

from zx.chrome import (  # noqa: E402
    _http_json,
    default_profile_dir,
    kill_browser,
    launch_chrome,
    wait_for_debug_port,
)


def main() -> int:
    profile = default_profile_dir()
    process, port = launch_chrome(profile, headless=True, url="about:blank")
    print(f"chrome pid={process.pid} port={port}")
    try:
        if not wait_for_debug_port(port, 15):
            print("调试端口不通")
            return 1
        targets = _http_json(port, "/json/list")
        page = next(t for t in targets if t.get("type") == "page")
        ws = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=30)
        counter = {"id": 0}

        def send(method: str, params: dict | None = None) -> None:
            counter["id"] += 1
            ws.send(json.dumps({"id": counter["id"], "method": method, "params": params or {}}))

        send("Network.enable")
        send("Page.enable")
        send("Page.navigate", {"url": "https://www.zhixue.com/htm-vessel/"})

        deadline = time.time() + 14
        urls: dict[str, dict] = {}
        xhr: list[dict] = []
        while time.time() < deadline:
            ws.settimeout(max(0.5, deadline - time.time()))
            try:
                msg = json.loads(ws.recv())
            except Exception:
                break
            method = msg.get("method")
            params = msg.get("params") or {}
            if method == "Network.requestWillBeSent":
                req = params.get("request") or {}
                url = req.get("url", "")
                kind = params.get("type")
                if kind in ("XHR", "Fetch"):
                    xhr.append({"method": req.get("method"), "url": url,
                                "type": kind, "postData": (req.get("postData") or "")[:300]})
                urls[url] = {"type": kind}
            elif method == "Network.responseReceived":
                url = (params.get("response") or {}).get("url", "")
                if url in urls:
                    urls[url]["status"] = (params.get("response") or {}).get("status")

        # 页面上已加载的脚本（比 Network 更全，含懒加载之后已加载的）
        send("Runtime.evaluate", {"expression": "JSON.stringify(performance.getEntriesByType('resource').map(e=>e.name))", "returnByValue": True})
        loaded: list[str] = []
        ws.settimeout(5)
        for _ in range(30):
            try:
                msg = json.loads(ws.recv())
            except Exception:
                break
            result = ((msg.get("result") or {}).get("result") or {}).get("value")
            if result:
                loaded = json.loads(result)
                break

        out = Path("out")
        out.mkdir(exist_ok=True)
        (out / "library_probe.json").write_text(
            json.dumps({"urls": urls, "xhr": xhr, "loaded": loaded}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        scripts = sorted({u for u in loaded if u.endswith(".js")} | {u for u in urls if u.endswith(".js")})
        print(f"脚本 {len(scripts)} 个，XHR {len(xhr)} 条")
        for item in xhr[:40]:
            print("  XHR", item["method"], item["url"][:150])
        for url in scripts[:40]:
            print("  JS ", url)
        ws.close()
    finally:
        kill_browser(process)
    return 0


if __name__ == "__main__":
    sys.exit(main())

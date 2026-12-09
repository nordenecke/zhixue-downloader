"""读抓包结果，按「像不像试卷库接口」排序，并把 JSON 结构摊开看一眼。

用法：

    python probe/cap_report.py probe/cap/20261209-173000
    python probe/cap_report.py probe/cap/20261209-173000 --top 15 --show-keys

输出：
    1) 候选排行：score / 方法 / URL / 状态 / 体量
    2) --show-keys：前 N 条的响应 JSON 键路径（看返回结构像不像题目列表）
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any, Dict, List


def _walk(node: Any, prefix: str = "", depth: int = 0, out: List[str] | None = None) -> List[str]:
    out = out if out is not None else []
    if depth > 3 or len(out) > 60:
        return out
    if isinstance(node, dict):
        for key, value in node.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            kind = type(value).__name__
            if isinstance(value, (dict, list)):
                size = len(value)
                out.append(f"{path} ({kind}[{size}])")
                _walk(value, path, depth + 1, out)
            else:
                preview = str(value)[:60].replace("\n", " ")
                out.append(f"{path} = {preview}")
    elif isinstance(node, list) and node:
        out.append(f"{prefix}[] 首元素类型 {type(node[0]).__name__}")
        _walk(node[0], f"{prefix}[0]", depth + 1, out)
    return out


def load_index(cap_dir: str) -> List[Dict[str, Any]]:
    path = os.path.join(cap_dir, "index.jsonl")
    if not os.path.exists(path):
        raise SystemExit(f"找不到 {path}，先跑抓包（mitm_capture.py 或 har_extract.py）")
    rows: List[Dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="抓包结果分析")
    parser.add_argument("cap_dir", help="抓包输出目录（含 index.jsonl）")
    parser.add_argument("--top", type=int, default=12, help="打印前几条候选")
    parser.add_argument("--show-keys", action="store_true", help="展开前几条的 JSON 结构")
    args = parser.parse_args(argv)

    rows = load_index(args.cap_dir)
    rows.sort(key=lambda item: (-int(item.get("score") or 0), int(item.get("seq") or 0)))
    print(f"共 {len(rows)} 条请求，按候选度排序：\n")
    print(f"{'分数':>4}  {'方法':<6} {'状态':<4} {'URL'}")
    for row in rows[: args.top]:
        print(f"{row.get('score', 0):>4}  {row.get('method', ''):<6} {row.get('status', ''):<4} {row.get('url', '')}")

    if args.show_keys:
        print("\n=== 结构预览 ===")
        for row in rows[: args.top]:
            flow_path = os.path.join(args.cap_dir, row.get("file", ""))
            if not os.path.exists(flow_path):
                continue
            with open(flow_path, "r", encoding="utf-8") as handle:
                flow = json.load(handle)
            body = flow.get("response_body")
            print(f"\n--- #{row.get('seq')} {row.get('method')} {row.get('url')}")
            if isinstance(body, (dict, list)):
                for line in _walk(body)[:25]:
                    print("   ", line)
            else:
                print("    非 JSON，前 200 字：", str(body)[:200].replace("\n", " "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

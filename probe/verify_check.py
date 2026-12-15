"""Check exported report folders: JSON remote URLs, assets count, md image refs resolved."""
import glob
import io
import json
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
root = sys.argv[1] if len(sys.argv) > 1 else "out/verify2"
URL = re.compile(r'https?://[^"\s<>)\\]+')
MD_IMG = re.compile(r'!\[[^\]]*\]\(([^)]+)\)')
total = 0
bad = 0
for p in sorted(glob.glob(os.path.join(root, "**", "report.json"), recursive=True)):
    total += 1
    d = json.load(io.open(p, encoding="utf-8"))
    d2 = {k: v for k, v in d.items() if k != "markdown"}
    urls = sorted(set(URL.findall(json.dumps(d2, ensure_ascii=False))))
    folder = os.path.dirname(p)
    assets = glob.glob(os.path.join(folder, "*.assets", "*"))
    md_path = os.path.join(folder, "report.md")
    missing = []
    if os.path.exists(md_path):
        md = io.open(md_path, encoding="utf-8").read()
        for ref in MD_IMG.findall(md):
            if ref.startswith("http"):
                missing.append(ref)
            elif not os.path.exists(os.path.join(folder, ref)):
                missing.append(ref)
    if urls or missing:
        bad += 1
        if bad <= 25:
            print("!", os.path.relpath(folder, root)[:80], "remote", len(urls), "assets", len(assets), "md_missing", len(missing))
            for u in urls[:3]:
                print("    ", u[:140])
            for u in missing[:3]:
                print("    md:", u[:140])
print(f"folders={total} problems={bad}")

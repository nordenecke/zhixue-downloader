"""扫描 probe/cap 抓包，寻找 subjectCode 与 subjectName 的对应关系。"""
import glob
import io
import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")
# 匹配 JSON 对象里的 subjectCode / subjectName（顺序不限，窗口小）
pair1 = re.compile(r'"subjectName"\s*:\s*"([^"]{1,16})"[^{}]{0,120}?"subjectCode"\s*:\s*"?(\d+)"?')
pair2 = re.compile(r'"subjectCode"\s*:\s*"?(\d+)"?[^{}]{0,120}?"subjectName"\s*:\s*"([^"]{1,16})"')
hits = {}
for p in glob.glob("probe/cap/**/*", recursive=True):
    if not os.path.isfile(p) or p.endswith((".png", ".jpg", ".jpeg", ".gif")):
        continue
    try:
        t = io.open(p, encoding="utf-8", errors="ignore").read()
    except Exception:
        continue
    for m in pair1.finditer(t):
        k = (m.group(2), m.group(1))
        hits[k] = hits.get(k, 0) + 1
    for m in pair2.finditer(t):
        k = (m.group(1), m.group(2))
        hits[k] = hits.get(k, 0) + 1
for k, v in sorted(hits.items()):
    print(k, v)

# 也找 subjectList 之类的数组
for p in glob.glob("probe/cap/**/*", recursive=True):
    if not os.path.isfile(p) or p.endswith((".png", ".jpg", ".jpeg", ".gif")):
        continue
    try:
        t = io.open(p, encoding="utf-8", errors="ignore").read()
    except Exception:
        continue
    for m in re.finditer(r'"name"\s*:\s*"(物理选修|化学选修|生物选修|美术|生物学)"[^{}]{0,80}?"(?:code|value|id)"\s*:\s*"?([\w-]+)"?', t):
        print("named:", m.group(1), m.group(0)[:120])
    for m in re.finditer(r'[^{}]{0,60}"(物理选修|化学选修|生物选修)"[^{}]{0,60}', t):
        s = m.group(0)
        if "subjectCode" in s or "subjectId" in s or "code" in s:
            print("ctx:", s[:150])

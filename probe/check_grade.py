import glob, io, json, re, sys

sys.stdout.reconfigure(encoding="utf-8")
p = [x for x in glob.glob("out/verify/**/report.json", recursive=True) if "sp81" in x][0]
s = io.open(p, encoding="utf-8").read()
pat = re.compile(r'"([A-Za-z0-9_]*(?:grade|Grade|level|Level)[A-Za-z0-9_]*)"\s*:\s*([^,}\n]{1,40})')
seen = set()
for m in pat.finditer(s):
    pair = (m.group(1), m.group(2).strip()[:40])
    if pair not in seen:
        seen.add(pair)
        print(pair)

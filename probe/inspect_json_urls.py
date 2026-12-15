import glob, io, json, re, sys

sys.stdout.reconfigure(encoding="utf-8")
pat = re.compile(r'https?://[^"\s<>)\\]+')
for p in glob.glob("out/verify2/**/report.json", recursive=True):
    d = json.load(io.open(p, encoding="utf-8"))
    d2 = {k: v for k, v in d.items() if k != "markdown"}
    s2 = json.dumps(d2, ensure_ascii=False)
    urls = sorted(set(pat.findall(s2)))
    print("==", p.split("verify2\\")[-1][:50], len(urls))
    for u in urls[:15]:
        print("  ", u[:160])

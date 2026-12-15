import glob, io, json, re, sys

sys.stdout.reconfigure(encoding="utf-8")
pat = re.compile(r'https?://[^"\s<>)\\]+')


def walk(node, path=""):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from walk(v, f"{path}.{k}" if path else k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, f"{path}[{i}]")
    elif isinstance(node, str):
        for m in pat.findall(node):
            yield path, m


for p in glob.glob("out/verify2/**/report.json", recursive=True):
    if "sp81" not in p and "88bd" not in p:
        continue
    d = json.load(io.open(p, encoding="utf-8"))
    d2 = {k: v for k, v in d.items() if k != "markdown"}
    by_path = {}
    for path, url in walk(d2):
        base = re.sub(r"\[\d+\]", "[]", path)
        by_path.setdefault(base, set()).add(url)
    print("==", p.split("verify2\\")[-1][:50])
    for base, urls in sorted(by_path.items(), key=lambda kv: -len(kv[1]))[:20]:
        print(f"  {len(urls):3d}  {base}  e.g. {sorted(urls)[0][:110]}")

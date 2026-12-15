"""把全量导出目录拆成「只要 Markdown + 图片」和「只要 JSON + 图片」两棵同构目录树。

用法: python probe/split_export.py [src] [md_dir] [json_dir]
  src      默认 out/full_export（export-reports --formats json md 的输出）
  md_dir   默认 MD  （只放 report.md 与 *.assets 图片）
  json_dir 默认 JSON（只放 report.json 与 *.assets 图片）

图片用硬链接（同卷）或复制（跨卷）落盘，避免同一张图存两份占空间；
report.md / report.json 始终真实复制，两边互不影响。
"""
import glob
import os
import shutil
import sys

sys.stdout.reconfigure(encoding="utf-8")

src = sys.argv[1] if len(sys.argv) > 1 else "out/full_export"
md_root = sys.argv[2] if len(sys.argv) > 2 else "MD"
json_root = sys.argv[3] if len(sys.argv) > 3 else "JSON"


def link_or_copy(s, d):
    os.makedirs(os.path.dirname(d), exist_ok=True)
    if os.path.exists(d):
        os.remove(d)
    try:
        os.link(s, d)
    except OSError:
        shutil.copy2(s, d)


n_md = n_json = n_img = 0
for jp in sorted(glob.glob(os.path.join(src, "**", "report.json"), recursive=True)):
    rd = os.path.relpath(os.path.dirname(jp), src)
    src_dir = os.path.join(src, rd)

    # ---- JSON 树
    jdst = os.path.join(json_root, rd)
    os.makedirs(jdst, exist_ok=True)
    shutil.copy2(jp, os.path.join(jdst, "report.json"))
    n_json += 1

    # ---- MD 树
    mp = os.path.join(src_dir, "report.md")
    if not os.path.isfile(mp):
        print("缺少 report.md:", rd)
        continue
    mdst = os.path.join(md_root, rd)
    os.makedirs(mdst, exist_ok=True)
    shutil.copy2(mp, os.path.join(mdst, "report.md"))
    n_md += 1

    # ---- 图片目录（report.assets / paper.assets …）
    for ad in sorted(glob.glob(os.path.join(src_dir, "*.assets"))):
        if not os.path.isdir(ad):
            continue
        an = os.path.basename(ad)
        for f in sorted(os.listdir(ad)):
            fp = os.path.join(ad, f)
            if not os.path.isfile(fp):
                continue
            for dst_root in (mdst, jdst):
                d = os.path.join(dst_root, an, f)
                if dst_root is mdst:
                    # 第一棵树用硬链接/复制；第二棵树对 MD 已放的文件再链接一次
                    pass
                link_or_copy(fp, d)
                n_img += 1

print(f"MD reports {n_md}, JSON reports {n_json}, image links {n_img}")

"""透明边裁剪的离线自测（不需要网络、不需要点任何按钮）。"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from zx.images import clean_transparent, trim_transparent  # noqa: E402


def make_padded(path: Path, size=(400, 120), core=(80, 24)) -> tuple:
    """造一张「大画布 + 中间一点内容」的透明 PNG，返回内容外接框。"""
    im = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    x = (size[0] - core[0]) // 2
    y = (size[1] - core[1]) // 2
    draw.rectangle([x, y, x + core[0] - 1, y + core[1] - 1], fill=(20, 90, 200, 255))
    im.save(path)
    return x, y, x + core[0], y + core[1]


def opaque_pixels(path: Path) -> int:
    with Image.open(path) as im:
        return sum(1 for a in im.convert("RGBA").getchannel("A").getdata() if a > 0)


def main() -> int:
    ok = True
    tmp = Path(tempfile.mkdtemp(prefix="zx-img-"))

    def check(name: str, cond: bool) -> None:
        nonlocal ok
        ok = ok and bool(cond)
        print(("  ok   " if cond else "  FAIL ") + name)

    # 1) 大字画布 + 小内容 → 应被裁到内容附近
    p1 = tmp / "padded.png"
    x1, y1, x2, y2 = make_padded(p1)
    before = opaque_pixels(p1)
    changed = trim_transparent(p1, margin=2)
    with Image.open(p1) as im:
        w1, h1 = im.size
    check("有透明边时返回 True", changed)
    check(f"画布收缩到内容附近（{w1}x{h1}）", w1 <= (x2 - x1) + 5 and h1 <= (y2 - y1) + 5)
    check("非透明像素一个没丢", opaque_pixels(p1) == before)

    # 2) 已经很紧的图 → 不动
    p2 = tmp / "tight.png"
    Image.new("RGBA", (40, 40), (255, 0, 0, 255)).save(p2)
    check("本来就紧的图不再裁", trim_transparent(p2) is False)
    with Image.open(p2) as im:
        check("尺寸未变", im.size == (40, 40))

    # 3) 全透明图 → 不动
    p3 = tmp / "empty.png"
    Image.new("RGBA", (100, 100), (0, 0, 0, 0)).save(p3)
    check("全透明图跳过", trim_transparent(p3) is False)

    # 3.5) 带「科大讯飞」式浅灰水印 → 水印清零、只剩真内容
    p35 = tmp / "watermarked.png"
    im = Image.new("RGBA", (600, 100), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    for wx in range(0, 600, 120):
        draw.text((wx, 40), "科大讯飞", fill=(160, 160, 160, 90))
    draw.rectangle([20, 40, 40, 60], fill=(0, 0, 0, 255))
    im.save(p35)
    info = clean_transparent(p35)
    with Image.open(p35) as im2:
        w35, h35 = im2.size
    check("水印图被处理", bool(info) and info["removed"] > 0)
    check(f"水印已清理、画布收到内容（{w35}x{h35}）", w35 <= 40 and h35 <= 40)

    # 4) 无 alpha 的 JPG → 不动
    p4 = tmp / "photo.jpg"
    Image.new("RGB", (200, 50), (30, 30, 30)).save(p4, "JPEG")
    check("JPG 跳过", trim_transparent(p4) is False)

    print("全部通过" if ok else "有失败项")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

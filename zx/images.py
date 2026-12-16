"""图片后处理：去掉「科大讯飞」类半透明水印底纹，并裁掉四周透明空白。

智学网导出的题图/图标常见两种浪费：

1. 整块画布 + 一点点内容 → 四周大片透明；
2. 透明区铺着一层浅灰半透明水印（科大讯飞底纹）→ 看着像「脏底」，
   而且会把图片的外接框撑满整幅，导致怎么裁都裁不紧。

处理顺序：先按「低 alpha + 中性灰 + 中亮度」把水印像素清零，再把
接近全透明的残留（alpha ≤ alpha_floor）归零，最后按内容外接框裁剪。
全程 1:1 拷贝像素，不缩放、不重采样，dpi 等元信息保留。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

_ALPHA_MODES = ("RGBA", "LA", "PA")
_IMG_SUFFIXES = (".png", ".gif", ".webp", ".bmp")

# 水印判定：中性灰（RGB 通道差很小）+ 亮度中等（不是纯黑文字、也不是纯白纸）+ 低 alpha
_WM_NEUTRAL = 24
_WM_LOW = 120
_WM_HIGH = 205
_WM_ALPHA_MAX = 120


def pillow_available() -> tuple[bool, str]:
    """真实尝试加载 Pillow，返回 (是否可用, 错误信息)。

    ``find_spec`` 只能确认目录存在；cp312 解释器加载 cp314 的 ``_imaging.pyd``
    时会在这里抛 ImportError，必须实际 import 才能发现。
    """
    try:
        from PIL import Image  # noqa: F401
    except Exception as exc:  # noqa: BLE001 - 任何加载失败都只是「不可用」
        return False, f"{exc.__class__.__name__}: {exc}"
    return True, ""


def _strip_watermark(im, *, neutral: int = _WM_NEUTRAL) -> Tuple[object, int]:
    """把半透明中性灰的水印像素置为全透明，返回 (新图, 去掉的像素数)。"""
    from PIL import Image, ImageChops

    r, g, b, a = im.split()
    mask = ImageChops.add(
        ImageChops.difference(r, g), ImageChops.difference(g, b)
    ).point(lambda v: 255 if v <= neutral else 0)
    mask = ImageChops.multiply(mask, r.point(lambda v: 255 if _WM_LOW <= v <= _WM_HIGH else 0))
    mask = ImageChops.multiply(mask, a.point(lambda v: 255 if v <= _WM_ALPHA_MAX else 0))
    removed = mask.histogram()[255]
    if not removed:
        return im, 0
    out = im.copy()
    out.putalpha(ImageChops.subtract(a, mask))
    return out, removed


def clean_transparent(
    path: Path,
    *,
    margin: int = 2,
    alpha_floor: int = 16,
    threshold: float = 0.90,
) -> Optional[dict]:
    """去水印 + 裁透明边；返回统计信息，未改动时返回 None。

    - ``margin``：裁完四周留的透明像素（防抗锯齿被切）；
    - ``alpha_floor``：alpha 低于此值的残留（近透明噪点）归零后再算外接框；
    - ``threshold``：内容占比已达此值视为「本来就紧」，只去水印不裁。
    """
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover
        return None

    path = Path(path)
    if not path.exists() or path.suffix.lower() not in _IMG_SUFFIXES:
        return None

    try:
        with Image.open(path) as src:
            if src.mode not in _ALPHA_MODES:
                return None
            info = dict(src.info)
            im = src.convert("RGBA")

        # 所有像素都高于水印/透明阈值时，既没有可去的水印也没有可裁的透明边，
        # 直接返回，省掉逐通道 mask 计算（大量不透明题图走这条快路径）。
        alpha_min, _alpha_max = im.getchannel("A").getextrema()
        if alpha_min > _WM_ALPHA_MAX:
            return None

        im, removed = _strip_watermark(im)
        alpha = im.getchannel("A").point(lambda v: 0 if v <= alpha_floor else v)
        im.putalpha(alpha)
        bbox = alpha.getbbox()
        if bbox is None:
            return None

        width, height = im.size
        left, top, right, bottom = bbox
        area = max(0, right - left) * max(0, bottom - top)
        too_tight = width * height == 0 or area / float(width * height) >= threshold

        new_w, new_h = width, height
        if not too_tight:
            left = max(0, left - margin)
            top = max(0, top - margin)
            right = min(width, right + margin)
            bottom = min(height, bottom + margin)
            if (left, top, right, bottom) != (0, 0, width, height):
                im = im.crop((left, top, right, bottom))
                new_w, new_h = im.size

        if not removed and (new_w, new_h) == (width, height):
            return None

        params = {}
        if "dpi" in info:
            params["dpi"] = info["dpi"]
        suffix = path.suffix.lower()
        out_format = "PNG" if suffix == ".png" else (
            "WEBP" if suffix == ".webp" else "PNG"
        )
        im.save(path, format=out_format, **params)
        return {
            "removed": removed,
            "before": (width, height),
            "after": (new_w, new_h),
        }
    except Exception:  # noqa: BLE001 - 后处理失败不应影响下载
        return None


def trim_transparent(path: Path, *, margin: int = 2, threshold: float = 0.90) -> bool:
    """兼容旧接口：只做去水印 + 裁剪，返回是否改动过文件。"""
    return clean_transparent(path, margin=margin, threshold=threshold) is not None

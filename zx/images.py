"""图片后处理：裁掉四周透明空白，内容居中，保持原像素密度（不缩放）。

智学网很多题图/图标是「整块画布 + 一点点内容」，四周大量透明像素，导出后
在 Markdown/PDF 里会留下一大片空白。这里在图片落盘后做一次「按 alpha 通道取
内容外接框」的裁剪：像素 1:1 拷贝（不重采样），只改画布大小。
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

_ALPHA_MODES = ("RGBA", "LA", "PA")


def _alpha_bbox(im) -> Optional[Tuple[int, int, int, int]]:
    """返回内容外接框（相对原图），全透明时返回 None。"""
    try:
        alpha = im.getchannel("A")
    except (ValueError, KeyError):
        return None
    bbox = alpha.getbbox()
    return bbox


def trim_transparent(
    path: Path,
    *,
    margin: int = 2,
    threshold: float = 0.90,
) -> bool:
    """把 PNG 四周的透明边裁掉，内容居中；返回是否真的改过文件。

    - ``margin``：裁完后四周留的透明像素（防止抗锯齿被切掉）；
    - ``threshold``：内容面积占比超过这个值就认为「本来就很紧」，不动；
    - 只处理带 alpha 的 PNG/JPG（JPG 无 alpha 会直接跳过）；
    - 1:1 拷贝像素，不缩放、不重采样。
    """
    try:
        from PIL import Image
    except ImportError:  # pragma: no cover - 无 PIL 时静默跳过
        return False

    path = Path(path)
    if not path.exists() or path.suffix.lower() not in (".png", ".gif", ".webp", ".bmp"):
        return False

    try:
        with Image.open(path) as src:
            if src.mode not in _ALPHA_MODES:
                return False
            bbox = _alpha_bbox(src)
            if bbox is None:
                return False
            width, height = src.size
            left, top, right, bottom = bbox
            area = max(0, right - left) * max(0, bottom - top)
            if width * height == 0 or area / float(width * height) >= threshold:
                return False

            left = max(0, left - margin)
            top = max(0, top - margin)
            right = min(width, right + margin)
            bottom = min(height, bottom + margin)
            if (left, top, right, bottom) == (0, 0, width, height):
                return False

            info = dict(src.info)
            cropped = src.crop((left, top, right, bottom))
            # 原样保存，保留 dpi 等信息（像素密度不变）
            params = {}
            if "dpi" in info:
                params["dpi"] = info["dpi"]
            cropped.save(path, format="PNG", **params)
        return True
    except Exception:  # noqa: BLE001 - 后处理失败不应该影响下载
        return False

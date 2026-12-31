"""仅对离线校样作确定性材质示意。差异核算不依赖绘制方法。"""
from hashlib import sha256
from io import BytesIO
import json

import cv2
import numpy as np
from PIL import Image


def png(pixels):
    buffer = BytesIO()
    Image.fromarray(pixels).save(buffer, "PNG")
    return buffer.getvalue()


def digest(raw):
    return sha256(raw).hexdigest()


def _check(parent, mask):
    if (not isinstance(parent, np.ndarray) or parent.dtype != np.uint8 or parent.ndim != 3
            or parent.shape[2] != 3 or max(parent.shape) > 1024
            or not isinstance(mask, np.ndarray) or mask.dtype != np.bool_
            or mask.shape != parent.shape[:2] or not mask.any() or mask.all()):
        raise ValueError("需要同尺寸 RGB 校样和包含内外区域的布尔选区")


def replace(parent, mask, material):
    """固定屏幕像素间距的纹理，不代表模型输出或构件实际尺寸。"""
    _check(parent, mask)
    y, x = np.nonzero(mask)
    if material == "brick":
        joint = (y % 12 == 0) | ((x + (y // 12 % 2) * 14) % 28 == 0)
        tint = ((y // 12 * 7 + x // 28 * 13) % 17 - 8)[:, None]
        texture = np.where(joint[:, None], [239, 220, 198], [171, 81, 53] + tint)
    elif material == "oak":
        grain = (7 * np.sin(1.7 * x + np.sin(y / 22)) + (x // 16 * 13) % 19 - 9)[:, None]
        texture = np.where((x % 16 == 0)[:, None], [96, 69, 47], [201, 159, 105] + grain)
    else:
        raise ValueError("未知材质")
    result = parent.copy()
    result[mask] = np.rint(texture * .85 + parent[mask] * .15).astype(np.uint8)
    return result


def differences(parent, mask, result):
    """精确 RGB 变化。行优先编号，斜角相接属于同一区；边框为半开区间。"""
    _check(parent, mask)
    if not isinstance(result, np.ndarray) or result.shape != parent.shape or result.dtype != np.uint8:
        raise ValueError("改版与父图不匹配")
    changed = np.any(parent != result, axis=2)
    inside = changed & mask
    outside = changed & ~mask
    count, labels, stats, _ = cv2.connectedComponentsWithStats(outside.astype(np.uint8), connectivity=8)
    # 用每个区域最先出现的真实像素定位，避免空心区域的质心落在无变化处。
    ids, first = np.unique(labels, return_index=True)
    areas = []
    for index in np.argsort(first):
        label = ids[index]
        if label == 0:
            continue
        left, top, width, height, size = map(int, stats[label])
        y, x = divmod(int(first[index]), mask.shape[1])
        areas.append(dict(id=len(areas) + 1, pixels=size, point=[x, y],
                          box=[left, top, left + width, top + height]))
    if count != len(areas) + 1 or sum(a["pixels"] for a in areas) != int(outside.sum()):
        raise ValueError("区外清单与实际像素不符")
    overlay = np.zeros_like(parent)
    overlay[inside] = [27, 169, 161]
    overlay[outside] = [245, 92, 30]
    return (dict(selected=int(mask.sum()), inside=int(inside.sum()), outside=int(outside.sum()),
                 total=int(changed.sum()), regions=areas), overlay)


def binding(source, summary, images):
    """按角色绑定实际字节；相同差异分布的两份父图也不能交换记录。"""
    hashes = {name: digest(raw) for name, raw in images.items()}
    record = dict(source=source, summary=summary, hashes=hashes, schema="material-proof-v1")
    serial = json.dumps(record, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return digest(serial.encode("ascii")), hashes

"""只对自造住宅夹具转移参照色板。用途与归档记录分别核对。"""
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json

import numpy as np
from PIL import Image

from packages.A.R16c.archive import check_rights
from packages.B.R04a.common import render


# 顺序与 demo.house 的色块相对应。参照由本包构造，只有八个等宽纯色。
SURFACES = ("edf1f0", "f9f5ea", "e7ca9a", "af9277", "467784", "375c6a", "644638", "213e47")
PALETTES = {
    "clay": ("f8edda", "ffe1af", "df855e", "a14c40", "376266", "233e47", "ffc866", "382d32"),
    "tide": ("e2eef1", "fcfaf1", "8fbeb3", "457b86", "254567", "193052", "ec994c", "182b41"),
}
PURPOSE = "R07b-palette-practice-v1"
ORIGIN = "自制八色参照"


def digest(data):
    return sha256(data).hexdigest()


def seal(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii"))


def png(array):
    with BytesIO() as buf:
        Image.fromarray(array).save(buf, "PNG")
        return buf.getvalue()


def rgb(data, size):
    with Image.open(BytesIO(data), formats=["PNG"]) as im:
        if im.size != size or im.mode != "RGB" or im.is_animated:
            raise ValueError("图像尺寸或格式不符")
        return np.array(im)


def board(key):
    strip = np.frombuffer(bytes.fromhex("".join(PALETTES[key])), dtype=np.uint8).reshape(1, 8, 3)
    return png(strip.repeat(64, axis=0).repeat(96, axis=1))


@dataclass(frozen=True)
class Permit:
    project: str
    asset: str
    palette: str
    purpose: str
    snapshot: str


def register(archive, pid, key):
    row = archive.add(pid, board(key), key + ".png", ORIGIN, PURPOSE)
    return Permit(pid, row["asset_id"], key, PURPOSE, seal(row))


def reference(archive, pid, permit):
    if (permit.project != pid or permit.purpose != PURPOSE or permit.palette not in PALETTES):
        raise ValueError("参照用途或项目不符")
    row, raw = archive.read(pid, permit.asset)
    check_rights(row["rights"])
    if (row["asset_id"] != permit.asset or row["project_id"] != pid or row["role"] != "original"
            or row["origin"] != dict(type="upload", declared_source=ORIGIN)
            or row["rights"]["authorization_ref"] != PURPOSE or row["rights"]["external_processing"] != "denied"
            or row["sha256"] != digest(raw) or raw != board(permit.palette) or seal(row) != permit.snapshot):
        raise ValueError("参照登记变化")
    return row, raw


def _codes(image):
    data = image.astype(np.uint32)
    return (data[:, :, 0] << 16) | (data[:, :, 1] << 8) | data[:, :, 2]


def transfer(parent, standard, swatch, source, normalization):
    """先替换原始色块再复用归一变换，避免插值边缘残留父图颜色。"""
    base = rgb(parent, (1024, 1024))
    norm = _codes(rgb(standard, (1024, 1024)))
    palette = rgb(swatch, (768, 64))[32, 48::96]
    with Image.open(BytesIO(source), formats=["PNG"]) as im:
        if im.size not in ((1601, 1201), (1599, 901)) or im.mode != "RGB" or im.is_animated:
            raise ValueError("原图格式不符")
        if render(im, normalization) != standard:
            raise ValueError("原图与归一图不一致")
        codes = _codes(np.asarray(im))
    painted = np.zeros((*codes.shape, 3), dtype=np.uint8)
    covered = np.zeros(codes.shape, dtype=bool)
    counts = []
    body = np.zeros(norm.shape, dtype=bool)
    for code, color in zip(SURFACES, palette, strict=True):
        original = codes == int(code, 16)
        painted[original] = color
        covered |= original
        mask = norm == int(code, 16)
        mask[:45] = False
        if code in SURFACES[1:7]:
            body |= mask
        counts.append(int(mask.sum()))
    if not covered.all():
        raise ValueError("不是已知的自造住宅色块")
    toned = rgb(render(Image.fromarray(painted), normalization), (1024, 1024))
    offset, size = normalization["offset"], normalization["scaled_size"]
    x0, y0 = offset["x"], offset["y"]
    region = np.s_[max(45, y0):y0 + size["height"], x0:x0 + size["width"]]
    light = base[region].astype(np.int16).sum(axis=2, dtype=np.int16) // 3
    result = base.copy()
    result[region] = np.clip(toned[region] + ((light - 160) // 8)[:, :, None], 0, 255)
    # 侧窗可能完全不可见。保留零计数，不用其他表面代填。
    if not all(counts[i] for i in (0, 1, 2, 4)):
        raise ValueError("缺少背景、屋面、正面或正面窗色块")
    y, x = np.nonzero(body)
    span = min(1024, int(max(np.ptp(x), np.ptp(y)) * 1.25) + 1)

    def start(values):
        return max(0, min(1024 - span, (int(values.min()) + int(values.max()) - span) // 2))
    return png(result), counts, [start(x), start(y), span]

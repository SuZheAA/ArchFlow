"""仅适用于 R04c 自造长方体。光向量从表面指向光源，世界坐标 Z 向上。"""
from itertools import product
import math

import numpy as np

from packages.B.R04a import common


LIGHTS = {
    "A": {"direction": [-55, -25, 100], "tint": [100, 97, 90]},
    "B": {"direction": [55, 15, 100], "tint": [83, 92, 100]},
}
SHAPE = (1024, 1024)


def dimensions(case):
    if case in ("RH-P", "RH-O"):
        return 11400, 9600, 6000
    if case in ("SU-P", "SU-O"):
        return 450, 380, 240
    raise ValueError("未知自造夹具")


def direction(vector):
    sun = np.asarray(vector, dtype=np.float64)
    if sun.shape != (3,) or not np.isfinite(sun).all() or sun[2] <= 0:
        raise ValueError("光源必须在地平面以上")
    return sun / math.hypot(*sun)


def blocked(x, y, box, sun):
    """地面点朝光源发射射线。三个轴上的命中参数区间有公共部分时被遮挡。"""
    dx, dy, dz = direction(sun)
    x, y = np.broadcast_arrays(x, y)
    lo = np.zeros(x.shape)
    hi = np.full(x.shape, box[2] / dz)
    for origin, extent, delta in ((x, box[0], dx), (y, box[1], dy)):
        if delta == 0:
            hi[(origin < 0) | (origin > extent)] = -1
        else:
            a, b = -origin / delta, (extent - origin) / delta
            lo = np.maximum(lo, np.minimum(a, b))
            hi = np.minimum(hi, np.maximum(a, b))
    return (hi >= lo) & (hi > 0)


def project_ground(camera, size, norm, box, sun):
    """八角投到地面。只用于检查取景和缩小计算范围。"""
    dx, dy, dz = direction(sun)
    vertices = []
    for x, y, z in product(*[(0, length) for length in box]):
        p = common.project(camera, size, (x - z * dx / dz, y - z * dy / dz, 0))
        if p is None or common.locate(norm, common.forward(norm, p)) != "content":
            raise ValueError("投影超出自造图有效范围")
        vertices.append(common.forward(norm, p))
    return np.asarray(vertices)


def ground(camera, size, norm, u, v):
    """反解归一图连续坐标到世界地面。无正向交点时返回无效位。"""
    right, up, front = (np.asarray(axis) for axis in common.axes(camera))
    eye = np.asarray(camera["position"])
    px, py = common.inverse(norm, (u, v))
    x, y = px - size["width"] / 2, size["height"] / 2 - py
    fov = camera["vertical_fov_deg"]
    if fov is None:
        step = camera["parallel_height"] / size["height"]
        origin = eye + (x[..., None] * right + y[..., None] * up) * step
        ray = np.broadcast_to(front, origin.shape)
    else:
        step = 2 * math.tan(math.radians(fov / 2)) / size["height"]
        origin = eye
        ray = front + (x[..., None] * right + y[..., None] * up) * step
    valid = ray[..., 2] < -1e-12
    t = np.divide(-origin[..., 2], ray[..., 2], out=np.zeros_like(x, dtype=float), where=valid)
    world = origin + ray * t[..., None]
    return world[..., 0], world[..., 1], valid & (t > 0)


def shadow(camera, size, norm, box, sun):
    uv = project_ground(camera, size, norm, box, sun)
    left, top = np.floor(uv.min(axis=0)).astype(int)
    right, bottom = np.ceil(uv.max(axis=0)).astype(int)
    result = np.zeros(SHAPE, dtype=bool)
    if not (0 <= left < right <= 1024 and 0 <= top < bottom <= 1024):
        raise ValueError("投影框无效")
    for y0 in range(top, bottom, 64):
        y1 = min(y0 + 64, bottom)
        row, col = np.mgrid[y0:y1, left:right]
        x, y, valid = ground(camera, size, norm, col + .5, row + .5)
        result[y0:y1, left:right] = valid & blocked(x, y, box, sun)
    return result


def _surface(ref, color):
    return np.all(ref == color, axis=2)


def render(parent, ref, camera, size, norm, case):
    """从同一父图加两组示意光。颜色增益只做视觉说明，不换算照度。"""
    if any(a.shape != SHAPE + (3,) or a.dtype != np.uint8 for a in (parent, ref)):
        raise ValueError("只支持自造 RGB 归一图")
    if camera["position"][2] <= 0 or norm["target_size"] != {"width": 1024, "height": 1024}:
        raise ValueError("相机或尺寸不符")
    side_x = -1 if case.startswith("RH-") else 1
    planes = [(_surface(ref, (231, 202, 154)), (0, -1, 0)),
              (_surface(ref, (175, 146, 119)), (side_x, 0, 0)),
              (_surface(ref, (249, 245, 234)), (0, 0, 1))]
    bg = _surface(ref, (237, 241, 240))
    bg[:45] = False
    result = {}
    for key, params in LIGHTS.items():
        sun = params["direction"]
        mask = shadow(camera, size, norm, dimensions(case), sun) & bg
        if not mask.any():
            raise ValueError("该光向没有可见地面投影")
        image = parent.copy()
        image[mask] = np.rint(parent[mask] * [.52, .58, .66]).astype(np.uint8)
        tint = np.asarray(params["tint"]) / 100
        for surface, normal in planes:
            diffuse = max(0., np.dot(normal, direction(sun)))
            gain = (.64 + .44 * diffuse) * tint
            pixels = parent[surface] * gain
            image[surface] = np.rint(pixels).clip(0, 255).astype(np.uint8)
        image[:45] = parent[:45]
        result[key] = (image, mask)
    if np.array_equal(result["A"][1], result["B"][1]):
        raise ValueError("两组投影无法区分")
    return result

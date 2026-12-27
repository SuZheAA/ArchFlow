"""仅对校样库已核对的标准图做内存预览，不写入控制条件或生成任务。"""
from hashlib import sha256
from io import BytesIO
from typing import Literal

from fastapi import Response
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from packages.A.R16b.projects import ProjectError, timestamp
from packages.A.R16c.archive import check_rights
from packages.A.R16e.jobs import uid
from packages.B.R05a import edge


class EdgeRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    source: int = Field(ge=0)
    configuration: str = Field(pattern="^[0-9a-f]{64}$")
    low: int = Field(ge=0, le=edge.MAX_THRESHOLD)
    high: int = Field(ge=0, le=edge.MAX_THRESHOLD)
    mode: Literal["edges", "overlay"]


def preview(archive, pid, load, body):
    # 在同一连接上检测其他连接的提交，包括末次重读过程中发生的撤权。
    with archive.ws.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        image, headers = _calculate(archive, pid, load, body)
        if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
            raise ProjectError("VERSION_STALE")
    return Response(image, media_type="image/png", headers=headers)


def _calculate(archive, pid, load, body):
    _, ref = load(body.source)
    view = ref["view"]
    original, _ = archive.read(pid, view["asset_id"])
    normalized, raw = archive.read(pid, view["normalization"]["asset_id"])
    if original["sha256"] != ref["original_sha256"] or normalized["sha256"] != ref["normalized_sha256"]:
        raise ProjectError("DIGEST_MISMATCH")
    params = dict(edge.PX_CANNY, low_threshold=body.low, high_threshold=body.high)
    ids = dict(control_id=uid("ctl"), asset_id=uid("ast"), created_at=timestamp())
    inputs = view, original, normalized, raw
    result = edge.extract(*inputs, params, ids)
    control, asset, png = result["control"], result["control_asset"], result["control_png"]
    if (result["errors"] or result["pending"] or not png or not control or not asset
            or control["canny"] != params or edge.recheck(control, asset, png, *inputs)):
        raise ProjectError("CONTROL_MISMATCH")
    image = edge.overlay(raw, png) if body.mode == "overlay" else png
    with Image.open(BytesIO(png)) as edges:
        count = edges.histogram()[255]
    headers = {
        "X-Edge-Pixels": str(count),
        "X-Edge-Request": f"{body.configuration}:{body.low}:{body.high}:{body.mode}",
        "X-Edge-SHA256": asset["sha256"],
        "X-Image-SHA256": sha256(image).hexdigest(),
    }
    # 外部进程可在计算过程中撤权、归档或替换文件。回传前重新核验整个配置和素材。
    if load(body.source)[1] != ref:
        raise ProjectError("VERSION_STALE")
    check_rights(original["rights"])
    check_rights(normalized["rights"])
    return image, headers

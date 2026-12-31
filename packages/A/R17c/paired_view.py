"""从既有配对批次临时回读。根目录、固定清单与批次由本机启动者指定。"""
import argparse
from base64 import b64encode
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from json import dumps
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock

from fastapi import Request, Response
from fastapi.responses import FileResponse
from PIL import Image

from packages.A.R16b.projects import ProjectError
from packages.A.R17b.preview import application
from .paired import _read_batch, reopen


def _png(image):
    buf = BytesIO()
    image.save(buf, "PNG")
    return b64encode(buf.getvalue()).decode("ascii")


def _depth_pins(item):
    # 原协议按行、列存，浏览器按 x、y 画。只复核输入，不估算输出深度。
    from packages.B.EXP.anon import check_pins
    meta = item["source"]
    if meta.get("depth_map") != "inverse near-white, invalid black" or "depth_pins" not in meta:
        raise ValueError("depth convention")
    check_pins(meta, item["images"])
    return [dict(x=x, y=y, gray=value) for y, x, value, _ in meta["depth_pins"]]


def _recipe(item):
    # reopen 已核对全部文件与运行记录。按 GPU/run.py 的 N/C/D 分支只列本次使用的仓库。
    settings = item["settings"]
    arm = item["arm"]

    def identity(repo):
        revision, = {r["revision"] for r in item["models"] if r["repo"] == repo}
        return repo + "@" + revision

    base = identity("stabilityai/stable-diffusion-xl-base-1.0")
    control = None
    if arm != "N":
        mode = {"C": "canny", "D": "depth"}[arm]
        params = settings["control"]
        control = dict(model=identity(f"diffusers/controlnet-{mode}-sdxl-1.0"),
                       scale=params["scale"], start=params["start"], end=params["end"])
    return dict(base=base, control=control, prompt_version=item["prompt_version"],
                planned_steps=settings["steps"], scheduler=settings["scheduler"],
                guidance=settings["guidance"], strength=settings["strength"])


def _frame(item):
    with Image.open(BytesIO(item["output"]), formats=["PNG"]) as im:
        output = Image.frombytes("RGB", im.size, im.tobytes())
    images = item["images"]
    arm = item["arm"]
    # 叠图仅供查阅。深度背景用有效掩膜剔除，边缘以红线显示。
    layer = pins = None
    if arm == "C":
        edge = Image.new("RGBA", output.size, (235, 35, 47, 255))
        edge.putalpha(Image.fromarray(images["canny"]))
        layer = _png(edge)
    elif arm == "D":
        pins = _depth_pins(item)
        depth = Image.fromarray(images["depth"]).convert("RGBA")
        depth.putalpha(Image.fromarray(images["mask"]))
        layer = _png(depth)
    row = item["request"]
    frame = dict(version=item["version"], arm=arm, repeat=item["repeat"], sha256=item["output_sha256"],
                 seed=item["settings"]["seed"], steps=row["steps"], seconds=round(row["total_s"], 3),
                 allocated_mib=round(row["peak_allocated"] / 2**20, 1),
                 source=_png(Image.fromarray(images["input"])), result=_png(output), layer=layer, pins=pins)
    # 重编码的预览不等于原归档。固定顺序绑定版本、归档摘要和三个图位，防止误拼。
    payload = [frame[key] for key in ("version", "sha256", "source", "result", "layer")]
    if arm == "D":
        # 等灰度的位置可能不唯一。按近、远次序绑定两处实际显示的坐标。
        payload.append([[p["x"], p["y"], p["gray"]] for p in pins])
    frame["preview_sha256"] = sha256(dumps(payload, separators=(",", ":")).encode("ascii")).hexdigest()
    end = datetime.fromisoformat(item["source"]["use_until"])
    remaining = int((end - datetime.now(timezone.utc)).total_seconds())
    if remaining < 1:
        raise ProjectError("AUTH_DENIED")
    return dict(frame, recipe=_recipe(item), valid_seconds=min(remaining, 900))


def viewer(root, inventory, pin, batch, port, token):
    app = application([], port, token)
    lock = Lock()

    def read(version=None):
        with lock:
            try:
                prepare = None if version is None else _frame
                return _read_batch(root, inventory, pin, batch, version, prepare)
            except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError,
                    Image.DecompressionBombError, OverflowError, RecursionError) as exc:
                raise ProjectError("STATE_INCONSISTENT") from exc

    @app.get("/api/paired/list")
    def versions(request: Request):
        if request.query_params:
            return Response(status_code=400)
        return read()

    @app.get("/api/paired/frame")
    def frame(request: Request):
        query = request.query_params.multi_items()
        if len(query) != 1 or query[0][0] != "version":
            return Response(status_code=400)
        return read(query[0][1])

    @app.get("/paired")
    def page():
        return FileResponse(Path(__file__).with_name("paired.html"))

    @app.get("/paired.css")
    def style():
        return FileResponse(Path(__file__).with_name("paired.css"), media_type="text/css")

    @app.get("/paired.js")
    def script():
        return FileResponse(Path(__file__).with_name("paired.js"), media_type="text/javascript")

    return app


def main():
    import socket
    import uvicorn
    cli = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("inventory", type=Path)
    cli.add_argument("pin")
    cli.add_argument("batch")
    cli.add_argument("--port", type=int, default=8725)
    args = cli.parse_args()
    if not 1024 <= args.port <= 65535:
        cli.error("请使用本机非特权端口")
    # 地址公开前先核对整组和深度方向，服务启动后仍逐次复查。
    try:
        batch = (args.root, args.inventory, args.pin, args.batch)
        rows = reopen(*batch)
        _depth_pins(reopen(*batch, rows[4]["version"]))
    except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError,
            Image.DecompressionBombError, OverflowError, RecursionError):
        cli.error("请检查归档、批次、深度校验点和授权期限")
    token = token_urlsafe(32)
    app = viewer(**vars(args), token=token)
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", args.port))
        except OSError:
            cli.error("本机端口不可用，请选择其他端口")
        server = uvicorn.Server(uvicorn.Config(app, proxy_headers=False, access_log=False))
        print(f"http://127.0.0.1:{args.port}/paired#{token}", flush=True)
        server.run(sockets=[sock])


if __name__ == "__main__":
    main()

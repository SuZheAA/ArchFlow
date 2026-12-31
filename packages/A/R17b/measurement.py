"""双投影原图复测。页面不提供登记坐标，不接收复测记录。"""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock
from time import monotonic, time

from fastapi import Response
from fastapi.responses import FileResponse
from sqlalchemy.exc import SQLAlchemyError

from packages.A.R02b.compiler import digest, InvalidBrief
from packages.A.R04c.workflow import Workflow
from packages.A.R16b.projects import ProjectError, Projects
from packages.A.R16c.archive import check_rights
from packages.B.R04a.common import forward
from .preview import application


FORMAT = "archflow.source-points.1"
ERRORS = (ProjectError, InvalidBrief, SQLAlchemyError, OSError, ValueError, TypeError,
          LookupError, AttributeError, OverflowError, RecursionError)


def require(condition):
    if not condition:
        raise ValueError("无法核验来源或复测记录")


def load_pair(flow, pid, keys):
    ws = flow.archive.ws
    require(ws.store.read_only and len(keys) == 2)
    items, rights = [], []
    with ws.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        for key, projection in zip(keys, ("perspective", "orthographic")):
            ref = flow.configs.load(pid, key)["reference"]
            view = ref["view"]
            host = view["host"]
            group = [host[k] for k in ("kind", "version", "exporter", "source_model_sha256", "export_batch")]
            require(host["kind"] in ("rhino", "sketchup") and host["source_model_sha256"]
                    and host["export_batch"].strip() and view["projection"] == projection)
            if items:
                require(group == first)
            else:
                first = group
            labels = [point["label"] for point in view["anchors"]]
            require(len(labels) == len(set(labels)) == 4 and all(label.strip() for label in labels))
            image, raw = flow.archive.read(pid, view["asset_id"])
            normal, _ = flow.archive.read(pid, view["normalization"]["asset_id"])
            require(image["role"] == "original" and image["media_type"] == "image/png"
                    and image["exif_orientation"] in (None, 1)
                    and sha256(raw).hexdigest() == image["sha256"] == ref["original_sha256"]
                    and normal["sha256"] == ref["normalized_sha256"])
            rights.extend([image["rights"], normal["rights"]])
            info = dict(host=host["kind"], projection=projection, labels=labels,
                        sha256=image["sha256"], **image["pixel_size"])
            info["binding"] = digest([FORMAT, pid, key, info])
            items.append((info, raw, ref))
        for key, (_, _, ref) in zip(keys, items):
            require(flow.configs.load(pid, key)["reference"] == ref)
        for right in rights:
            check_rights(right)
        expiries = [datetime.fromisoformat(r["expires_at"]).timestamp() for r in rights if r["expires_at"]]
        require(db.exec_driver_sql("PRAGMA data_version").scalar_one() == stamp)
    return items, min(expiries, default=None)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def compare(items, data):
    """只计算各轴绝对差的最大值。无法辨认保留为空，不判定合格。"""
    require(len(data) <= 8192)
    result = json.loads(data.decode("utf8"), object_pairs_hook=unique)
    require(type(result) is dict and result.keys() == {"format", "views"} and result["format"] == FORMAT)
    require(type(result["views"]) is list and len(result["views"]) == len(items) == 2)
    report = []
    for row, (info, _, ref) in zip(result["views"], items):
        require(type(row) is dict and row.keys() == {"binding", "points"} and row["binding"] == info["binding"])
        points = row["points"]
        require(type(points) is list and len(points) == 4)
        view = ref["view"]
        diffs = []
        for i, point in enumerate(points):
            anchor = view["anchors"][i]
            entry = dict(label=anchor["label"], source_px=None, normalized_px=None)
            if point is not None:
                require(type(point) is list and len(point) == 2 and point not in points[:i]
                        and all(type(n) in (int, float) and 0 <= n < limit
                                for n, limit in zip(point, (info["width"], info["height"]))))
                for field, xy in (("source", point), ("normalized", forward(view["normalization"], point))):
                    entry[field + "_px"] = max(abs(a - b) for a, b in zip(xy, anchor[field]))
            diffs.append(entry)
        report.append(dict(projection=info["projection"], binding=info["binding"], differences=diffs))
    return report


def measure(flow, pid, keys, port, token):
    require(token and flow.archive.ws.store.read_only)
    app = application((), port, token)

    # 同一次复测只允许缩短期限。把已见的最晚系统时间沿单调时钟向前推。
    lock = Lock()
    offset = time() - monotonic()

    def deadline(expiry):
        nonlocal offset
        with lock:
            tick, wall = monotonic(), time()
            offset = max(offset, wall - tick)
            if expiry is None:
                return None
            remaining = expiry - (tick + offset)
            require(remaining > 0 and expiry > wall)
            # 新开的页面也只能取得剩余额度，不能因系统时间回拨而延长。
            return int(remaining * 1000)

    @app.get("/measure")
    def page():
        return FileResponse(Path(__file__).with_name("measure.html"), media_type="text/html")

    @app.get("/measure.js")
    def script():
        return FileResponse(Path(__file__).with_name("measure.js"), media_type="text/javascript")

    @app.get("/measure.css")
    def styles():
        return FileResponse(Path(__file__).with_name("measure.css"), media_type="text/css")

    @app.get("/api/points/{slot}")
    def read(slot: str, response: Response):
        if slot not in ("info", "0", "1"):
            return Response(status_code=404)
        try:
            deadline(None)
            items, expiry = load_pair(flow, pid, keys)
            budget = deadline(expiry)
            if slot == "info":
                response.headers["X-Preview-Remaining-Ms"] = str(budget) if budget is not None else "none"
                return dict(format=FORMAT, expires=expiry, views=[i[0] for i in items])
            info, raw, _ = items[int(slot)]
            return Response(raw, media_type="image/png", headers={"X-Source": info["binding"]})
        except ERRORS:
            return Response(status_code=409)

    return app


def main():
    import uvicorn
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="包含 archflow.db 的本机目录")
    parser.add_argument("project")
    parser.add_argument("keys", nargs=2, help="同批透视、正投影配置摘要，按此顺序")
    parser.add_argument("--port", type=int, default=8722)
    parser.add_argument("--check", type=Path, help="复测结束后在本机比对 JSON")
    args = parser.parse_args()
    if not args.root.is_absolute() or not (args.root / "archflow.db").is_file() or not 1024 <= args.port <= 65535:
        parser.error("请检查本机目录和端口")
    store = None
    try:
        store = Projects(args.root, read_only=True)
        params = Workflow(store.for_owner("local")), args.project, args.keys
        if args.check is not None:
            require(args.check.is_file())
            with args.check.open("rb") as src:
                data = src.read(8193)
            print(json.dumps(compare(load_pair(*params)[0], data), indent=2, ensure_ascii=False))
            return
        load_pair(*params)
        token = token_urlsafe(32)
        app = measure(*params, args.port, token)
        print(f"原图复测 http://127.0.0.1:{args.port}/measure#{token}", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, proxy_headers=False)
    except ERRORS:
        parser.error("无法核验两份原图、授权或复测记录")
    finally:
        if store is not None:
            store.engine.dispose()


if __name__ == "__main__":
    main()

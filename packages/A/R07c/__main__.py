"""从自造住宅的 R04c 模拟父图生成离线双光向校样。"""
import argparse
from base64 import b64encode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from packages.A.R04c import demo
from packages.A.R16c.archive import check_rights
from .light import LIGHTS, dimensions, render


CASES = ("RH-P", "RH-O", "SU-P", "SU-O")


def digest(raw):
    return sha256(raw).hexdigest()


def seal(data):
    return digest(json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii"))


def _png(pixels):
    with BytesIO() as stream:
        Image.fromarray(pixels).save(stream, "PNG")
        return stream.getvalue()


def _rgb(raw):
    with Image.open(BytesIO(raw), formats=["PNG"]) as image:
        if image.size != (1024, 1024) or image.mode != "RGB" or image.is_animated:
            raise ValueError("校样格式不符")
        return np.asarray(image)


def _simulate(flow, pid, case):
    rhino = case.startswith("RH")
    meta = demo.rh(case) if rhino else demo.su(case)
    if rhino:
        meta["variant_id"] = None
    meta["view_type"] = "perspective" if case.endswith("-P") else "axon"
    raw = demo.house(case, meta)
    source = flow.archive.add(pid, raw, "drawing.png", "自造住宅投影", "self-test")
    view = flow.archive.register(pid, source["asset_id"], "rhino" if rhino else "sketchup",
                                 meta, demo.fx.registered(raw), demo.fx.anchors(case))
    fields = dict(demo.FIELDS, view=view["view_type"], projection=view["projection"])
    brief = flow.templates.save(pid, fields)["brief"]
    key = flow.configure(pid, brief["design_brief_id"], 1, view["source_view_id"], 42)
    row, created = flow.submit(pid, key, case)
    run = row["run"]["run_id"]
    item = flow.execute(pid, key, run, 1)
    if not created or demo.check_if(flow, pid, brief, view, item):
        raise ValueError("校样契约不符")
    return key, run, raw


def _prepare(flow, pid, case):
    key, run, raw = _simulate(flow, pid, case)
    return _read(flow, pid, case, key, run, raw)


def _verified_seed(run):
    """只接受本练习约定的显式种子和有效尝试的同值回执。"""
    number = run["effective_attempt_no"]
    attempts = run["attempts"]
    if type(number) is not int or number < 1 or number != len(attempts):
        raise ValueError("找不到有效尝试")
    attempt = attempts[number - 1]
    requested = run["request"]["settings"]
    actual = attempt["effective_settings"]
    if (type(attempt["attempt_no"]) is not int or attempt["attempt_no"] != number
            or attempt["status"] != "succeeded"
            or requested != [dict(name="seed", value=42, source="explicit")]
            or type(requested[0]["value"]) is not int
            or actual != [dict(name="seed", value=42, known=True)]
            or actual[0]["known"] is not True or type(actual[0]["value"]) is not int):
        raise ValueError("模拟父图种子不符")
    return actual[0]["value"]


def _read(flow, pid, case, key, run, raw):
    store = flow.archive.ws.store
    with store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        config = flow.configs.load(pid, key)
        item = flow._bound(pid, key).read(pid, run)
        result = item["result"]
        output_row = item.get("output")
        origin = output_row.get("origin") if isinstance(output_row, dict) else None
        view = config["reference"]["view"]
        rh = case.startswith("RH-")
        expected = "perspective" if case.endswith("-P") else "orthographic"
        if (config["mode"] != "simulated" or item["mode"] != "simulated"
                or item["run"]["status"] != "succeeded" or not result or result["simulated"] is not True
                or result["status"] != "valid" or (result["run_id"], result["project_id"]) != (run, pid)
                or type(result["attempt_no"]) is not int
                or result["attempt_no"] != item["run"]["effective_attempt_no"]
                or not isinstance(origin, dict) or type(origin.get("attempt_no")) is not int
                or origin["attempt_no"] != result["attempt_no"]
                or item["run"]["request"] != config["request"]
                or view["host"]["kind"] != ("rhino" if rh else "sketchup")
                or view["projection"] != expected):
            raise ValueError("模拟任务与视图不符")
        seed = _verified_seed(item["run"])
        archive = flow.archive
        original, source = archive.read(pid, view["asset_id"])
        norm, standard = archive.read(pid, view["normalization"]["asset_id"])
        asset, parent = archive.read(pid, result["asset_id"])
        if (asset != item["output"] or asset["origin"]["run_id"] != run or raw != source
                or type(asset["origin"]["attempt_no"]) is not int
                or asset["origin"]["attempt_no"] != result["attempt_no"]
                or original["sha256"] != digest(raw) or asset["sha256"] != digest(parent)
                or norm["sha256"] != digest(standard)):
            raise ValueError("任务资产不符")
        with Image.open(BytesIO(source), formats=["PNG"]) as im:
            size = dict(width=im.width, height=im.height)
        info = dict(case=case, projection=expected, task=run, configuration=key, seed=seed,
                    attempt=result["attempt_no"], view=view["source_view_id"], simulated=True,
                    source=digest(raw), normalized=digest(standard), camera=seal(view["camera"]),
                    normalization=seal(view["normalization"]), size=size, box=list(dimensions(case)))
        pair = _pair(info, parent, standard, view)
        for aid in (view["asset_id"], norm["asset_id"], asset["asset_id"]):
            check_rights(archive._get(db, pid, aid)["rights"])
        if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
            raise ValueError("生成期间项目已改变")
        return pair


def _pair(info, parent, standard, view):
    base, ref = _rgb(parent), _rgb(standard)
    frames = render(base, ref, view["camera"], info["size"], view["normalization"], info["case"])
    masks = {k: frame[1] for k, frame in frames.items()}
    common = masks["A"] & masks["B"]
    # 反例把 B 的地面投影换为 A，并在墙面加一小块异色。与普通校样分开绑定。
    damaged = frames["B"][0].copy()
    damaged[masks["B"]] = base[masks["B"]]
    damaged[masks["A"]] = frames["A"][0][masks["A"]]
    wall = np.all(ref == [231, 202, 154], axis=2)
    wall[:45] = False
    # 在墙身中取完整 11 × 11 方块，不能把细边的一个点误当作可见异色块。
    summed = np.pad(wall.astype(np.int32), ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    area = summed[11:, 11:] - summed[:-11, 11:] - summed[11:, :-11] + summed[:-11, :-11]
    candidates = np.argwhere(area == 121)
    if not len(candidates):
        raise ValueError("正面墙身不足以容纳反例")
    y, x = map(int, candidates[len(candidates) // 4])
    damaged[y:y + 11, x:x + 11] = [194, 36, 116]
    foreground = (masks["A"] | masks["B"] | wall | np.all(ref == [249, 245, 234], axis=2)
                  | np.all(ref == [175, 146, 119], axis=2))
    ys, xs = np.nonzero(foreground)
    span = min(1024, int(max(np.ptp(xs), np.ptp(ys)) * 1.16) + 1)

    def start(values):
        return max(0, min(1024 - span, (int(values.min()) + int(values.max()) - span) // 2))

    frame = [start(xs), start(ys), span]
    blobs = {"parent": parent, "left": _png(frames["A"][0]), "maskA": _png(masks["A"] * np.uint8(255)),
             "maskB": _png(masks["B"] * np.uint8(255))}
    pairs = []
    for example, pixels in (("normal", frames["B"][0]), ("exercise", damaged)):
        data = dict(blobs, right=_png(pixels))
        stats = dict(A=int(masks["A"].sum()), B=int(masks["B"].sum()), common=int(common.sum()),
                     disagreement=int((masks["A"] ^ masks["B"]).sum()))
        spec = dict(schema="light-pair-v1", source=info, lights=LIGHTS, example=example, focus=frame,
                    hashes={k: digest(raw) for k, raw in data.items()}, expected=stats)
        if example == "exercise":
            spec["artifact"] = [x + 5, y + 5]
        pairs.append((dict(spec=spec, id=seal(spec)), data))
    return pairs


def build():
    rows, images = [], {}
    with TemporaryDirectory() as directory:
        flow, pid = demo.project(Path(directory))
        try:
            for case in CASES:
                for row, data in _prepare(flow, pid, case):
                    rows.append(row)
                    for role, raw in data.items():
                        images[row["spec"]["hashes"][role]] = b64encode(raw).decode("ascii")
        finally:
            flow.archive.ws.store.engine.dispose()
    return dict(rows=rows, images=images)


def page(bundle):
    template = Path(__file__).with_name("pair.html").read_text(encoding="utf-8")
    script = Path(__file__).with_name("pair.js").read_text(encoding="utf-8")
    body = json.dumps(bundle, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace("/*SCRIPT*/", script).replace("/*BUNDLE*/", body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_html", type=Path)
    path = parser.parse_args().new_html
    if path.suffix.lower() != ".html" or path.exists() or path.is_symlink():
        parser.error("请提供尚不存在的 HTML 文件路径")
    document = page(build())
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(document)
    print("双光向校样已写入。仅含合成校样，不代表真实模型结果。")


if __name__ == "__main__":
    main()

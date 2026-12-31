"""从一次性合成项目生成可在本机断网打开的材质练习页。"""
import argparse
from base64 import b64encode
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from packages.A.R04c import demo
from packages.A.R16c.archive import check_rights
from .material import binding, differences, digest, png, replace


CASES = ("RH-P", "RH-O", "SU-P", "SU-O")
# 仅对应 demo.house 的自造平涂立面。新样本不得按相近颜色猜选区。
FACADES = {"front": (231, 202, 154), "roof": (249, 245, 234)}


def _rgb(raw):
    with Image.open(BytesIO(raw), formats=["PNG"]) as image:
        if image.size != (1024, 1024) or image.mode != "RGB" or image.is_animated:
            raise ValueError("校样格式不符")
        return np.asarray(image)


def _fixtures(flow, pid, case):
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
    return key, run


def _fault(result, mask):
    """只在专门标记的反例上制造三个区外差异，其中一个为单像素。"""
    damaged = result.copy()
    for row, col, h, w in [(110, 110, 7, 13), (445, 39, 12, 5), (900, 926, 1, 1)]:
        if mask[row:row+h, col:col+w].any():
            raise ValueError("反例与选区重叠")
        damaged[row:row+h, col:col+w] ^= 127
    return damaged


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


def _plate(flow, pid, key, run, case):
    store = flow.archive.ws.store
    with store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        config = flow.configs.load(pid, key)
        item = flow._bound(pid, key).read(pid, run)
        result = item["result"]
        output_row = item.get("output")
        origin = output_row.get("origin") if isinstance(output_row, dict) else None
        view = config["reference"]["view"]
        if (case not in CASES or config["mode"] != "simulated" or item["mode"] != "simulated"
                or item["run"]["status"] != "succeeded" or not result or result["simulated"] is not True
                or result["status"] != "valid" or result["run_id"] != run or result["project_id"] != pid
                or type(result["attempt_no"]) is not int
                or result["attempt_no"] != item["run"]["effective_attempt_no"]
                or not isinstance(origin, dict) or type(origin.get("attempt_no")) is not int
                or origin["attempt_no"] != result["attempt_no"]
                or item["run"]["request"] != config["request"]
                or view["host"]["kind"] != ("rhino" if case.startswith("RH") else "sketchup")
                or view["projection"] != ("perspective" if case.endswith("-P") else "orthographic")):
            raise ValueError("父图来源不符")
        seed = _verified_seed(item["run"])
        archive = flow.archive
        norm, standard = archive.read(pid, view["normalization"]["asset_id"])
        asset, parent = archive.read(pid, result["asset_id"])
        if (asset != item["output"] or asset["origin"]["run_id"] != run
                or type(asset["origin"]["attempt_no"]) is not int
                or asset["origin"]["attempt_no"] != result["attempt_no"]
                or asset["sha256"] != digest(parent) or norm["sha256"] != digest(standard)):
            raise ValueError("父图与任务记录不符")
        source = dict(case=case, task=run, configuration=key, attempt=result["attempt_no"],
                      view=view["source_view_id"], projection=view["projection"],
                      standard=norm["sha256"], simulated=True, seed=seed)
        plate = _variants(source, standard, parent)
        # 复核整个生成窗口。静态页面只导出本次临时库的自造图，不接收外部项目。
        for aid in (view["asset_id"], norm["asset_id"], asset["asset_id"]):
            check_rights(archive._get(db, pid, aid)["rights"])
        if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
            raise ValueError("生成过程中项目已变化")
        return plate


def _variants(source, standard, parent):
    base, ref = _rgb(parent), _rgb(standard)
    # 聚焦框只决定初始取景。选区、连通域和计数始终在整幅图上计算。
    visible = np.zeros(ref.shape[:2], dtype=bool)
    for color in (*FACADES.values(), (175, 146, 119), (70, 119, 132), (55, 92, 106)):
        visible |= np.all(ref == color, axis=2)
    ys, xs = np.nonzero(visible)
    if len(ys) == 0:
        raise ValueError("未找到自造住宅")
    span = min(1024, int(max(np.ptp(xs), np.ptp(ys)) * 1.22) + 1)
    def corner(axis):
        return max(0, min(1024 - span, (int(axis.min()) + int(axis.max()) - span) // 2))
    source = dict(source, focus=[corner(xs), corner(ys), span])
    results = []
    for face, rgb in FACADES.items():
        mask = np.all(ref == rgb, axis=2)
        mask[:45] = False  # 保留 R04c 的模拟标记。
        if mask.sum() < 1024:
            raise ValueError("演示区域过小，请检查自造输入")
        selection = png(mask.astype(np.uint8) * 255)
        for material in ("brick", "oak", "fault"):
            image = replace(base, mask, "brick" if material == "fault" else material)
            if material == "fault":
                image = _fault(image, mask)
            summary, changes = differences(base, mask, image)
            data = dict(parent=parent, mask=selection, candidate=png(image), changes=png(changes))
            spec = dict(source, face=face, material=material)
            link, hashes = binding(spec, summary, data)
            results.append((dict(id=link, source=spec, summary=summary, hashes=hashes), data))
    return results


def build():
    rows, images = [], {}
    with TemporaryDirectory() as directory:
        flow, pid = demo.project(Path(directory))
        try:
            for case in CASES:
                key, run = _fixtures(flow, pid, case)
                for row, data in _plate(flow, pid, key, run, case):
                    rows.append(row)
                    for k, value in data.items():
                        images[row["hashes"][k]] = b64encode(value).decode("ascii")
        finally:
            flow.archive.ws.store.engine.dispose()
    return dict(rows=rows, images=images)


def page(bundle):
    template = Path(__file__).with_name("proof.html").read_text(encoding="utf-8")
    script = Path(__file__).with_name("proof.js").read_text(encoding="utf-8")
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
    print("离线材质练习已写入。仅含合成校样，不代表真实模型结果。")


if __name__ == "__main__":
    main()

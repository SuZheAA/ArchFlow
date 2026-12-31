"""四种合成视图的参照色板对照页，不接收真实项目、外部参照或模型。"""
import argparse
from base64 import b64encode
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from packages.A.R04c import demo
from packages.A.R16c.archive import check_rights
from .palette import PALETTES, PURPOSE, digest, reference, register, seal, transfer


CASES = ("RH-P", "RH-O", "SU-P", "SU-O")


def simulate(flow, pid, case):
    if case not in CASES:
        raise ValueError("未知视图")
    rhino = case.startswith("RH")
    host = "rhino" if rhino else "sketchup"
    meta = demo.rh(case) if rhino else demo.su(case)
    if rhino:
        meta["variant_id"] = None
    meta["view_type"] = "perspective" if case.endswith("-P") else "axon"
    raw = demo.house(case, meta)
    asset = flow.archive.add(pid, raw, "view.png", "自造住宅", "self-test")
    view = flow.archive.register(pid, asset["asset_id"], host, meta, demo.fx.registered(raw), demo.fx.anchors(case))
    fields = dict(demo.FIELDS, view=view["view_type"], projection=view["projection"])
    brief = flow.templates.save(pid, fields)["brief"]
    key = flow.configure(pid, brief["design_brief_id"], 1, view["source_view_id"], 42)
    job, created = flow.submit(pid, key, case)
    run = job["run"]["run_id"]
    if not created or demo.check_if(flow, pid, brief, view, flow.execute(pid, key, run, 1)):
        raise ValueError("模拟任务契约不符")
    return key, run, digest(raw)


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


def read_case(flow, pid, case, task):
    key, run, source_digest = task
    config = flow.configs.load(pid, key)
    view = config["reference"]["view"]
    item = flow._bound(pid, key).read(pid, run)
    result = item["result"]
    output_row = item.get("output")
    origin = output_row.get("origin") if isinstance(output_row, dict) else None
    if (case not in CASES or view["host"]["kind"] != ("rhino" if case.startswith("RH") else "sketchup")
            or view["projection"] != ("perspective" if case.endswith("-P") else "orthographic")
            or config["mode"] != "simulated" or item["mode"] != "simulated"
            or item["run"]["request"] != config["request"] or item["run"]["status"] != "succeeded"
            or not result or result["simulated"] is not True or result["status"] != "valid"
            or (result["project_id"], result["run_id"]) != (pid, run)
            or type(result["attempt_no"]) is not int
            or result["attempt_no"] != item["run"]["effective_attempt_no"]
            or not isinstance(origin, dict) or type(origin.get("attempt_no")) is not int
            or origin["attempt_no"] != result["attempt_no"]):
        raise ValueError("任务与来源不符")
    seed = _verified_seed(item["run"])
    original, source = flow.archive.read(pid, view["asset_id"])
    norm, standard = flow.archive.read(pid, view["normalization"]["asset_id"])
    output, parent = flow.archive.read(pid, result["asset_id"])
    if (digest(source) != source_digest or source_digest != original["sha256"]
            or digest(standard) != norm["sha256"] or digest(parent) != output["sha256"]
            or output != item["output"] or output["origin"]["run_id"] != run
            or type(output["origin"]["attempt_no"]) is not int
            or output["origin"]["attempt_no"] != result["attempt_no"]):
        raise ValueError("模拟任务资产不一致")
    meta = dict(case=case, project=pid, run=run, attempt=result["attempt_no"], configuration=key,
                view=view["source_view_id"], projection=view["projection"], seed=seed,
                original=source_digest, normalized=digest(standard), camera=seal(view["camera"]),
                normalization=seal(view["normalization"]),
                parent=digest(parent), simulated=True)
    return meta, parent, standard, source, view["normalization"], [original, norm, output]


def collect(flow, pid, tasks, permits):
    archive = flow.archive
    images, rows, records = {}, [], []
    if tuple(tasks) != CASES or tuple(p.palette for p in permits) != tuple(PALETTES):
        raise ValueError("视图或参照缺失")
    with archive.ws.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        for case, task in tasks.items():
            meta, parent, standard, source, normalization, assets = read_case(flow, pid, case, task)
            records.extend(assets)
            for permit in permits:
                ref, swatch = reference(archive, pid, permit)
                records.append(ref)
                proof, counts, crop = transfer(parent, standard, swatch, source, normalization)
                spec = dict(meta, palette=permit.palette, reference=ref["asset_id"], permit=permit.snapshot,
                            purpose=PURPOSE, swatch=digest(swatch), output=digest(proof), counts=counts, crop=crop)
                rows.append(dict(spec=spec, id=seal(spec)))
                for raw in (parent, swatch, proof):
                    images[digest(raw)] = b64encode(raw).decode("ascii")
        # 直到全部视图完成才复核，捕捉生成后续视图时已撤销的前一张输入。
        for row in records:
            archive.confirm_read(pid, row["asset_id"], row)
        for row in records:
            check_rights(row["rights"])
        if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
            raise ValueError("生成期间登记已变化")
    return dict(rows=rows, images=images)


def build():
    with TemporaryDirectory() as tmp:
        flow, pid = demo.project(Path(tmp))
        try:
            permits = [register(flow.archive, pid, key) for key in PALETTES]
            tasks = {case: simulate(flow, pid, case) for case in CASES}
            return collect(flow, pid, tasks, permits)
        finally:
            flow.archive.ws.store.engine.dispose()


def page(bundle):
    template = Path(__file__).with_name("compare.html").read_text(encoding="utf-8")
    script = Path(__file__).with_name("compare.js").read_text(encoding="utf-8")
    body = json.dumps(bundle, ensure_ascii=True, separators=(",", ":")).replace("<", "\\u003c")
    return template.replace("/*SCRIPT*/", script).replace("/*BUNDLE*/", body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_html", type=Path)
    dest = parser.parse_args().new_html
    if dest.suffix.lower() != ".html" or dest.is_symlink() or dest.exists():
        parser.error("请指定尚不存在的 HTML 文件")
    html = page(build())
    with dest.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(html)
    print("已写入四视图、两套自造参照的离线练习。未调用真实模型。")


if __name__ == "__main__":
    main()

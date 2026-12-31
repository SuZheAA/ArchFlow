"""R06c 离线部分：准备双变体请求，核对两张固定相机导图，并由图片反查参数快照。

python -B -m packages.B.R06c.preview prepare <空文件夹> <R06b 结果文件夹>
python -B -m packages.B.R06c.preview check <文件夹> <独立台账中的 registration.json>
python -B -m packages.B.R06c.preview trace <文件夹> <独立台账中的 registration.json> <图片>
判定规则见 README.md。不调用 Rhino 或 Grasshopper。
"""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys

from packages.B.R04a import common, intake, pair, rhino
from packages.B.R06b import variant as v
from packages.B.R06c import export_pair

PACKAGES = Path(__file__).parents[1]
SCRIPTS = ("R06b/gh_host.py", "R04a/export_rhino.py", "R06c/export_pair.py")
CONTRAST = 8  # 面与背景的最小颜色差，低于它就提示疑似线框。只是提示线，不是验收标准
MALFORMED = (KeyError, TypeError, ValueError, AttributeError, IndexError)
RESULT = "result"  # 产出只写在这个子文件夹
PRODUCTS = {"report.json", "index.json", "records.json", *(f"{r}.normalized.png" for r in export_pair.RUNS)}
NOTE = "只核对文件与数值，不代表真实宿主验收"


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def digests_of(folder):
    return {p.name: digest(p) for p in Path(folder).iterdir() if p.is_file()}


def error(code, field, message):
    return common.error(code, field, message, "host")


def refused(exc):
    return exc.error if isinstance(exc, common.Refused) else error("SCHEMA_INVALID", None, f"文件格式不符（{type(exc).__name__}）")


# ---- 准备 ----

def prepare(folder, source, origin="host"):
    """从通过核对的 R06b 结果取定义和前两次参数（基准与只改层高）。不通过时抛出 ValueError。"""
    folder, source = Path(folder), Path(source)
    request, readback, digests = v.read(source / "request.json"), v.read(source / "readback.json"), digests_of(source)
    report, _ = v.review(request, readback, digests, "prj_r06csample01", origin)
    if report["status"] != "as_expected" or report["script"] != "same":
        raise ValueError(f"R06b 结果不可用：status={report['status']}，script={report.get('script')}")
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise ValueError("请使用空文件夹")
    (folder / "definition.ghx").write_bytes((source / "definition.ghx").read_bytes())
    v.write(folder / "request.json", {
        "format": "archflow-pair-request/1", "r06b_readback_sha256": digests["readback.json"],
        "definition_sha256": digests["definition.ghx"],
        "component_guids": {nick: guid for nick, _, guid in readback["runs"][0]["loaded"]},
        "runs": [{**r, "bake": True} for r in request["runs"][:2]]})


# ---- 单张图 ----

def script_state(recorded, name):
    """运行的脚本是否就是本检出中的那一份。换行符不同视为相同。"""
    if recorded is None:
        return "unknown"
    text = (PACKAGES / name).read_bytes().replace(b"\r\n", b"\n")
    return "same" if recorded in {sha256(t).hexdigest() for t in (text, text.replace(b"\n", b"\r\n"))} else "different"


def is_shaded(image, camera, mass):
    """屋顶和两个可见墙面上取四处，与同一行的画面边缘比颜色。线框图的面内就是背景色。"""
    size, rgb = {"width": image.width, "height": image.height}, image.convert("RGB")
    w, d, h = mass[3:]

    def colour(x, y):
        patch = [rgb.getpixel((min(max(x + i, 0), image.width - 1), min(max(y + j, 0), image.height - 1)))
                 for i in range(-3, 4) for j in range(-3, 4)]
        return [median(channel) for channel in zip(*patch)]

    hits = 0
    for p in ((.3 * w, .6 * d, h), (.6 * w, .3 * d, h), (.4 * w, 0, .3 * h), (0, .4 * d, .3 * h)):
        x, y = map(int, common.project(camera, size, p))
        hits += max(abs(a - b) for a, b in zip(colour(x, y), colour(3, y))) >= CONTRAST
    return hits >= 3  # 容许一个面恰好与背景同色


def look(folder, run, record, variant, item, measured, ledger, batch, now):
    """核对一版的导图。返回（错误，待补原因，摘要行，IF 记录或 None，归一图）。"""
    label, errors, pending = run["run"], [], []
    image, model = (name.format(label) for name in export_pair.OUTPUTS)
    row = {"image": image, "host_vs_if_px": None, "measured_vs_if_px": None, "shaded": None}
    if item is None or item["error"] is not None:
        return [error("HOST_FAILED", f"/views/{label}", "宿主没有为这一版出图")], pending, row, None, None
    if not (folder / image).is_file():
        return errors, [f"缺少文件 {image}"], row, None, None
    raw, description = (folder / image).read_bytes(), item["description"]
    if sha256(raw).hexdigest() != item["image_sha256"]:
        errors.append(error("DIGEST_MISMATCH", f"/views/{label}/image_sha256", "图片与出图时的摘要不符"))
    if not (folder / model).is_file():
        pending.append(f"缺少文件 {model}")
    elif not digest(folder / model) == item["model_sha256"] == description["source_model_sha256"]:
        errors.append(error("DIGEST_MISMATCH", f"/views/{label}/model_sha256", "模型与出图时的摘要不符"))
    if item["objects"] != sum(len(record["baked"][f]) for f in ("x_lines", "y_lines", "levels")) + 1:
        errors.append(error("HOST_FAILED", f"/views/{label}/objects", "出图时文档中的物件不只是这一版的"))
    if (description["export_batch"], description["rhino_version"]) != (batch, record["rhino_version"]):
        errors.append(error("SOURCE_MISMATCH", f"/views/{label}/description", "出图与求解的批次或宿主版本不同"))
    if description["view_name"] != f"{export_pair.VIEW}-{label}":
        errors.append(error("SOURCE_MISMATCH", f"/views/{label}/description/view_name", "视图说明不属于这一版"))

    key = sha256(f"{variant['variant_id']}/{item['image_sha256']}".encode()).hexdigest()[:16]
    picture, stored, orientation = common.open_png(raw)
    asset = {"contract": "asset", "contract_version": "1.0", "asset_id": "ast_" + key, "project_id": variant["project_id"],
             "role": "original", "filename": image, "media_type": "image/png", "sha256": sha256(raw).hexdigest(),
             "byte_length": len(raw), "pixel_size": stored, "exif_orientation": orientation,
             "origin": {"type": "upload", "declared_source": "自制参数体块"},
             "rights": {"local_use": "allowed", "external_processing": "denied", "authorization_ref": "LOCAL-ONLY",
                        "expires_at": None, "revoked_at": None}, "created_at": now}
    # 三维坐标由参数算出，不取宿主写的值
    mass = v.expected(run["values"])["mass"]
    points = [{"label": name, "world": list(p)} for name, p in export_pair.corners(mass)]
    given = measured.get(label) or {}
    anchors = [{**p, "source": given[p["label"]]} for p in points if given.get(p["label"])]
    registration = None
    if image in ledger["files"]:
        registration = {"ref": f"{ledger['export_batch']}/{image}", "sha256": ledger["files"][image], "registered_at": ledger["registered_at"],
                        "view_name": description["view_name"], "export_batch": ledger["export_batch"]}
    ids = {"source_view_id": "viw_" + key, "normalized_asset_id": "ast_n" + key, "created_at": now}
    result = rhino.adapt(asset, raw, {**description, "variant_id": variant["variant_id"]}, registration, anchors, ids, intake.TARGET)
    errors += result["errors"]
    pending += result["pending"]
    source_view = result["source_view"]
    if source_view and source_view["camera"]:
        camera, size = source_view["camera"], description["image_size"]
        world = [p["world"] for p in points]
        row["host_vs_if_px"] = intake.gap(camera, size, world, item["host_points"])
        row["measured_vs_if_px"] = intake.gap(camera, size, [a["world"] for a in anchors], [a["source"] for a in anchors])
        if row["host_vs_if_px"] is None:
            pending.append("没有可用的宿主对照点")
        elif row["host_vs_if_px"] > intake.REVIEW_PX:
            pending.append(f"宿主对照点与 IF 相机相差 {row['host_vs_if_px']} 像素，待人工核查")
        row["shaded"] = is_shaded(picture, camera, mass)
        if not row["shaded"]:
            pending.append("图面疑似线框而非着色，待人工查看")
    records = (asset, result["normalized_asset"], source_view) if source_view else None
    return errors, pending, row, records, result["normalized_png"]


# ---- 整批 ----

def inspect(folder, ledger, project_id, origin="host"):
    """核对整批。返回（报告，索引，IF 记录，归一图）。索引只收证据完整的图。"""
    folder = Path(folder)
    request, readback, measured = (v.read(folder / f"{n}.json") for n in ("request", "readback", "measured"))
    export_pair.check_request(request)
    if (readback["format"], ledger["format"]) != ("archflow-pair-readback/1", "archflow-pair-registration/1"):
        raise ValueError("格式版本不符")
    digests, runs, batch = digests_of(folder), request["runs"], readback["export_batch"]
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")

    # 共用证据有问题时，两张图都不可用
    errors, pending = [], []
    for name in ("request.json", "definition.ghx", "readback.json"):
        if name not in ledger["files"]:
            pending.append(f"台账没有登记 {name} 的摘要")
        elif digests.get(name) != ledger["files"][name]:
            errors.append(error("DIGEST_MISMATCH", f"/files/{name}", "文件与台账摘要不符"))
    if ledger["export_batch"] != batch:
        errors.append(error("SOURCE_MISMATCH", "/export_batch", "台账与读回不是同一批次"))
    if digests.get("definition.ghx") != request["definition_sha256"]:
        errors.append(error("DIGEST_MISMATCH", "/definition_sha256", "定义不是 R06b 核对过的那一份"))
    scripts = {name: script_state(readback["scripts"].get(name), name) for name in SCRIPTS}
    pending += [f"脚本 {name} 与本检出不一致或来源未知" for name, state in scripts.items() if state != "same"]
    solved, variants = v.review(request, readback, digests, project_id, origin)
    errors += [error("SOURCE_MISMATCH", "/runs", p) for p in solved["problems"]]

    rows, usable, records, images = [], [], list(variants), {}
    shared = bool(errors or pending)
    for run, record, solve, variant in zip(runs, readback["runs"], solved["runs"], variants):
        label = run["run"]
        row = {"run": label, "case": run["case"], "variant_id": variant["variant_id"], "changed": solve["changed"], "status": "rejected"}
        if solve["error"]:
            wrong, missing, found, png = [solve["error"]], [], None, None
        else:
            try:
                wrong, missing, more, found, png = look(folder, run, record, variant, readback["views"].get(label), measured, ledger, batch, now)
            except (common.Refused, *MALFORMED) as exc:  # 一张图坏了，不连累另一张
                wrong, missing, more, found, png = [refused(exc)], [], {}, None, None
            row.update(more)
            model = export_pair.OUTPUTS[1].format(label)
            if model not in ledger["files"]:
                missing.append(f"台账没有登记 {model} 的摘要")
            elif model in digests and digests[model] != ledger["files"][model]:
                wrong.append(error("DIGEST_MISMATCH", f"/files/{model}", "文件与台账摘要不符"))
        row.update(status="rejected" if wrong else "pending" if missing else "verified", errors=wrong, pending=missing)
        rows.append(row)
        if row["status"] == "verified" and not shared:
            usable.append((run, variant, found))
            records += found
            images[label] = png

    # 两版对照。任一张不可用就不比较
    changed, comparable = [], False
    if len(usable) == 2:
        (_, _, (asset_a, _, view_a)), (_, _, (asset_b, _, view_b)) = usable
        found = pair.compare_views(view_a, asset_a, view_b, asset_b)
        if solved["runs"][1]["comparison_error"]:
            found.append(solved["runs"][1]["comparison_error"])
        elif images[runs[0]["run"]] == images[runs[1]["run"]]:
            found.append(error("COMPARISON_INVALID", "/image", "参数已改，两张图却完全相同"))
        changed, comparable = solved["runs"][1]["changed"], not found
        errors += found
    failed = errors or any(r["errors"] for r in rows)
    waiting = pending or any(r["pending"] for r in rows)
    report = {"status": "rejected" if failed else "pending" if waiting else "complete", "note": NOTE, "origin": origin, "export_batch": batch,
              "scripts": scripts, "errors": errors, "pending": pending, "views": rows,
              "pair": {"comparable": comparable, "changed": changed}}
    index = [{"image": asset["filename"], "image_sha256": asset["sha256"], "normalized_sha256": normalized["sha256"],
              "source_view_id": view["source_view_id"], "run": run["run"], "variant_id": variant["variant_id"],
              "base_variant_id": variant["base_variant_id"], "changed_parameters": variant["changed_parameters"],
              "parameters": variant["parameters"], "parameters_sha256": variant["parameters_sha256"], "definition": variant["definition"],
              "model": {"file": export_pair.OUTPUTS[1].format(run["run"]), "sha256": view["host"]["source_model_sha256"]},
              "camera": view["camera"], "export_batch": batch, "r06b_readback_sha256": request["r06b_readback_sha256"]}
             for run, variant, (asset, normalized, view) in usable]
    return report, index, records, images


def trace(folder, ledger, image, project_id, origin="host"):
    """由图片内容反查，不看文件名，也不信旧的 index.json，每次重新核对。返回（是否成立，结果）。"""
    wanted = digest(image)
    report, index, _, _ = inspect(folder, ledger, project_id, origin)
    hit = next((e for e in index if wanted in (e["image_sha256"], e["normalized_sha256"])), None)
    if hit:
        return True, {"status": "traced", "pair_comparable": report["pair"]["comparable"], **hit}
    views = v.read(Path(folder) / "readback.json")["views"]
    row = next((r for r in report["views"] if (views.get(r["run"]) or {}).get("image_sha256") == wanted), None)
    if row is None:
        return False, {"status": "broken", "errors": [error("SOURCE_MISMATCH", "/image", "图片不属于这一批次")], "pending": []}
    return False, {"status": "broken", "run": row["run"], "errors": report["errors"] + row["errors"],
                   "pending": report["pending"] + row["pending"]}


# ---- 产出 ----

def save(folder, products):
    """写入 result 子文件夹。其中只要有一个文件不是上次核对写的，或写后被改过，就什么都不动。返回拒绝原因或 None。"""
    target = Path(folder) / RESULT
    listed = {}
    if target.is_symlink() or target.exists() and not target.is_dir():
        return f"{RESULT} 不是普通文件夹，没有写入"
    if target.exists():
        found = {p.name: p for p in target.iterdir()}
        try:
            listed = v.read(found["manifest.json"])["files"] if found else {}
            known = found.keys() - {"manifest.json"}
            ours = known == listed.keys() <= PRODUCTS and all(
                found[n].is_file() and not found[n].is_symlink() and digest(found[n]) == listed[n] for n in known)
        except (KeyError, TypeError, ValueError, AttributeError, OSError):
            ours = False
        if not ours:
            return f"{RESULT} 中有来源不明或改动过的文件，没有写入。请移走后重跑"
    target.mkdir(exist_ok=True)
    for name in listed:
        (target / name).unlink()
    for name, data in products.items():
        (target / name).write_bytes(data)
    v.write(target / "manifest.json", {"files": {name: sha256(data).hexdigest() for name, data in products.items()}})
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="固定相机双变体导图的准备、核对与反查")
    ap.add_argument("action", choices=("prepare", "check", "trace"))
    ap.add_argument("folder", type=Path)
    ap.add_argument("source", type=Path, help="prepare 填 R06b 结果文件夹，其余填独立台账中的 registration.json")
    ap.add_argument("image", type=Path, nargs="?", help="trace 要反查的图片")
    ap.add_argument("--project", default="prj_r06csample01", help="写入记录的项目编号")
    ap.add_argument("--synthetic", action="store_true", help="仅供自测，核对替身跑出的记录")
    args = ap.parse_args(argv)
    if (args.action == "trace") != (args.image is not None):
        ap.error("只有 trace 需要图片，且必须给出")
    origin = "synthetic" if args.synthetic else "host"
    if args.action == "prepare":
        try:
            prepare(args.folder, args.source, origin)
        except (ValueError, FileNotFoundError) as exc:
            ap.error(str(exc))
        return 0
    try:
        ledger = v.read(args.source)
        if args.action == "trace":
            ok, out = trace(args.folder, ledger, args.image, args.project, origin)
            print(json.dumps(out, ensure_ascii=False, indent=1))
            return 0 if ok else 1
        report, index, records, images = inspect(args.folder, ledger, args.project, origin)
    except FileNotFoundError as exc:
        report, index, records, images = {"status": "pending", "note": NOTE, "pending": [f"缺少文件 {Path(exc.filename).name}"]}, [], [], {}
    except (common.Refused, *MALFORMED) as exc:
        report, index, records, images = {"status": "rejected", "note": NOTE, "errors": [refused(exc)]}, [], [], {}
    if args.action == "check":
        products = {f"{n}.json": (json.dumps(d, ensure_ascii=False, indent=1) + "\n").encode()
                    for n, d in (("report", report), ("index", index), ("records", records))}
        products.update({f"{label}.normalized.png": png for label, png in images.items()})
        refusal = save(args.folder, products)
        if refusal:
            report["not_written"] = refusal
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if report["status"] == "complete" and "not_written" not in report else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())

"""R06c 自测。宿主是手写替身，图和数值都是自造的，没有运行 Rhino 或 Grasshopper。"""
import importlib.util
import json
from pathlib import Path
import shutil

from PIL import Image
import pytest

from packages.B.R04a import fixtures as fx
from packages.B.R06b import fake_gh, gh_host, variant as v
from packages.B.R06c import export_pair, fake_pair, preview

ROOT = Path(__file__).parents[3]


@pytest.fixture(scope="module")
def r06b(tmp_path_factory):
    """替身跑出的一份 R06b 结果，只读。"""
    folder = tmp_path_factory.mktemp("r06b")
    with pytest.MonkeyPatch.context() as mp:
        v.main(["prepare", str(folder)])
        fake_gh.install(mp)
        gh_host.run(str(folder))
    edit(folder / "readback.json", lambda d: [r.update(origin="synthetic") for r in d["runs"]])
    return folder


def edit(path, change):
    data = v.read(path)
    change(data)
    v.write(path, data)


def reseal(folder, ledger, *names):
    """改动后同步台账，避免摘要错误掩盖真正要测的问题。"""
    edit(ledger, lambda d: d["files"].update({n: preview.digest(folder / n) for n in names}))


def export(monkeypatch, r06b, tmp_path, measure=True, **host):
    """准备、运行宿主脚本、量点，返回（文件夹，独立台账）。"""
    folder, ledger = tmp_path / "导出", tmp_path / "registration.json"
    preview.prepare(folder, r06b, "synthetic")
    fake_pair.install(monkeypatch, **host)
    export_pair.run(str(folder))
    # 脚本固定写 host，替身跑出的记录在这里改标，免得混作宿主证据
    edit(folder / "readback.json", lambda d: [r.update(origin="synthetic") for r in d["runs"]])
    shutil.copy(folder / "registration.json", ledger)
    reseal(folder, ledger, "readback.json")
    if measure:
        views, points = v.read(folder / "readback.json")["views"], v.read(folder / "measured.json")
        for label, item in views.items():
            if item["error"] is None:
                with Image.open(folder / f"{label}.png") as im:
                    # 只取圆点，不取墙面
                    dots = im.convert("L").point(lambda g: 0 if g < 60 else 255)
                    names = [name for name, _ in export_pair.corners([0] * 6)]
                    points[label] = {name: fx.centre(dots, p, 5) for name, p in zip(names, item["host_points"], strict=True)}
        v.write(folder / "measured.json", points)
    return folder, ledger


@pytest.fixture
def batch(monkeypatch, r06b, tmp_path):
    return export(monkeypatch, r06b, tmp_path)


def run(action, folder, ledger, *more):
    return preview.main([action, str(folder), str(ledger), *map(str, more), "--synthetic"])


def check(folder, ledger):
    code = run("check", folder, ledger)
    return code, v.read(folder / "result/report.json"), v.read(folder / "result/index.json")


def found(report):
    return [(e["code"], e["field"]) for e in report["errors"] + [e for r in report["views"] for e in r["errors"]]]


# ---- 正常流程 ----

def test_full_run(batch):
    code, report, index = check(*batch)
    assert code == 0 and report["status"] == "complete" and report["origin"] == "synthetic"
    assert report["pair"] == {"comparable": True, "changed": ["层高"]}
    assert [r["host_vs_if_px"] < .001 and r["measured_vs_if_px"] < 1 and r["shaded"] for r in report["views"]] == [True, True]
    first, second = index
    assert [p["value"] for p in first["parameters"] if p["name"] == "层高"] == [3000]
    assert [p["value"] for p in second["parameters"] if p["name"] == "层高"] == [3300]
    assert second["base_variant_id"] == first["variant_id"] and second["changed_parameters"] == ["层高"]
    assert first["camera"] == second["camera"] and first["definition"] == second["definition"]
    assert first["model"]["sha256"] != second["model"]["sha256"]
    # 地面两角在两张图上不动，屋顶两角移动
    a, b = (v.read(batch[0] / "readback.json")["views"][k]["host_points"] for k in ("R00", "R01"))
    assert a[:2] == b[:2] and all(abs(p[1] - q[1]) > 10 for p, q in zip(a[2:], b[2:]))


def test_cold_start_images_are_shaded_without_grid(batch):
    """防止退回会出线框的截图接口。只查替身图，真实宿主按 README 复测。"""
    folder, _ = batch
    for label in ("R00", "R01"):
        with Image.open(folder / f"{label}.png") as im:
            colours = {c for _, c in im.getcolors()}
        assert set(fake_pair.COLOURS) <= colours and fake_pair.GRID not in colours


def test_records_satisfy_the_contract(batch):
    spec = importlib.util.spec_from_file_location("if_check", ROOT / "contracts/v1/check.py")
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    check(*batch)
    records = v.read(batch[0] / "result/records.json")
    project = {**next(r for r in v.read(ROOT / "contracts/v1/examples/valid.json")["records"] if r["contract"] == "project"),
               "project_id": "prj_r06csample01"}
    assert sorted(r["contract"] for r in records) == ["asset"] * 4 + ["source_view"] * 2 + ["variant"] * 2
    assert checker.validate([project, *records]) == []


def test_trace_goes_by_content_not_by_name(batch, tmp_path, capsys):
    folder, ledger = batch
    check(folder, ledger)
    (folder / "result/index.json").write_text("[]", "utf-8")  # 反查不依赖旧索引
    renamed = tmp_path / "随便改名.png"
    for source in ("R01.png", "result/R01.normalized.png"):
        shutil.copy(folder / source, renamed)
        capsys.readouterr()
        assert run("trace", folder, ledger, renamed) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["status"] == "traced" and out["run"] == "R01" and out["changed_parameters"] == ["层高"]
        assert out["definition"]["sha256"] == preview.digest(folder / "definition.ghx") and out["pair_comparable"]


def test_trace_reports_the_break(batch, tmp_path, capsys):
    folder, ledger = batch
    stranger = tmp_path / "外来.png"
    Image.new("RGB", (8, 8)).save(stranger)
    assert run("trace", folder, ledger, stranger) == 1
    assert json.loads(capsys.readouterr().out)["errors"][0]["field"] == "/image"
    (folder / "R01.3dm").write_bytes(b"other")
    assert run("trace", folder, ledger, folder / "R01.png") == 1
    out = json.loads(capsys.readouterr().out)
    assert out["run"] == "R01" and out["errors"][0]["code"] == "DIGEST_MISMATCH"
    assert run("trace", folder, ledger, folder / "R00.png") == 0  # 另一张的链条没有断


# ---- 宿主侧的失败 ----

def nudge(n, viewport, doc):
    if n == 1:
        viewport.CameraLocation = fake_pair.vec((-8700, -14400, 13001))


def zoom(n, viewport, doc):
    if n == 1:
        viewport.half_height *= 1.0001


@pytest.mark.parametrize("move, fields", [(nudge, {"/camera/position"}), (zoom, {"/camera/vertical_fov_deg"})])
def test_moved_camera_is_not_comparable(monkeypatch, r06b, tmp_path, move, fields):
    """每张图各自成立，只有两张放在一起才看得出相机动过。"""
    code, report, index = check(*export(monkeypatch, r06b, tmp_path, before_shot=move))
    assert code == 1 and not report["pair"]["comparable"] and [r["status"] for r in report["views"]] == ["verified"] * 2
    assert fields <= {f for _, f in found(report)} and len(index) == 2


def test_frozen_height_is_caught_and_the_base_is_kept(monkeypatch, r06b, tmp_path):
    def stuck(gdoc):
        next(o for o in gdoc.objects if o.NickName == "IN_HEIGHT").volatile.data = [3000.0]
    code, report, index = check(*export(monkeypatch, r06b, tmp_path, tweak=stuck))
    assert code == 1 and found(report) == [("PARAMETER_INVALID", "/inputs/层高")]
    assert [e["run"] for e in index] == ["R00"] and not report["pair"]["comparable"]


@pytest.mark.parametrize("host, field", [({"unit": "Meters"}, "/unit"), ({"locked": True}, "/solver_enabled")])
def test_document_faults(monkeypatch, r06b, tmp_path, host, field):
    code, report, index = check(*export(monkeypatch, r06b, tmp_path, **host))
    assert code == 1 and found(report)[0][1] == field and index == []


def test_failed_shot_keeps_the_other(monkeypatch, r06b, tmp_path):
    def fail(n, viewport, doc):
        if n == 1 or (n == 0 and list(doc.Objects)[0].Id > 0):
            raise RuntimeError("示例")
    code, report, index = check(*export(monkeypatch, r06b, tmp_path, before_shot=fail))
    assert code == 1 and found(report) == [("HOST_FAILED", "/views/R01")] and [e["run"] for e in index] == ["R00"]


def test_leftover_objects_stop_the_export(monkeypatch, r06b, tmp_path):
    with pytest.raises(RuntimeError, match="没有删干净"):
        export(monkeypatch, r06b, tmp_path, stuck=True)


def test_wireframe_waits_for_a_person(monkeypatch, r06b, tmp_path):
    code, report, index = check(*export(monkeypatch, r06b, tmp_path, wireframe=True))
    assert code == 1 and report["status"] == "pending" and index == []
    assert all(r["shaded"] is False and r["pending"] == ["图面疑似线框而非着色，待人工查看"] for r in report["views"])


@pytest.mark.parametrize("host, text", [({"objects": ["外来"]}, "空白"), ({"objects": ["隐藏"]}, "空白"), ({"size": (900, 1600)}, "横向"), ({"locked_lens": True}, "镜头")])
def test_refuses_before_solving(monkeypatch, r06b, tmp_path, host, text):
    if host.pop("locked_lens", None):
        monkeypatch.setattr(fake_pair.Viewport, "Camera35mmLensLength", property(lambda s: 50.0, lambda s, x: setattr(s, "half_height", 24.0)))
    with pytest.raises(RuntimeError, match=text):
        export(monkeypatch, r06b, tmp_path, **host)
    assert sorted(p.name for p in (tmp_path / "导出").iterdir()) == ["definition.ghx", "request.json"]


# ---- 收回文件后的核对。每次只改一项 ----

def test_unmeasured_images_are_pending(monkeypatch, r06b, tmp_path):
    code, report, index = check(*export(monkeypatch, r06b, tmp_path, measure=False))
    assert code == 1 and report["status"] == "pending" and index == [] and report["views"][0]["pending"] == ["定位点不足 4 个"]


@pytest.mark.parametrize("name, usable", [("R00.png", ["R01"]), ("R01.3dm", ["R00"]), ("definition.ghx", []), ("request.json", []), ("readback.json", [])])
def test_changed_file_is_rejected(batch, name, usable):
    folder, ledger = batch
    (folder / name).write_bytes((folder / name).read_bytes() + b" ")
    code, report, index = check(folder, ledger)
    assert code == 1 and report["status"] == "rejected" and "DIGEST_MISMATCH" in {c for c, _ in found(report)}
    assert [e["run"] for e in index] == usable


@pytest.mark.parametrize("name", ["R00.png", "R01.3dm", "measured.json", "readback.json", "definition.ghx"])
def test_missing_file(batch, name):
    folder, ledger = batch
    (folder / name).unlink()
    code, report, _ = check(folder, ledger)
    assert code == 1 and report["status"] != "complete"


def test_swapped_images_are_caught_even_if_every_digest_is_resealed(batch):
    folder, ledger = batch
    a, b = (folder / "R00.png").read_bytes(), (folder / "R01.png").read_bytes()
    (folder / "R00.png").write_bytes(b)
    (folder / "R01.png").write_bytes(a)

    def swap(d):
        first, second = d["views"]["R00"], d["views"]["R01"]
        first["image_sha256"], second["image_sha256"] = second["image_sha256"], first["image_sha256"]
    edit(folder / "readback.json", swap)
    edit(folder / "measured.json", lambda d: d.update(R00=d["R01"], R01=d["R00"]))  # 量点跟着图走
    reseal(folder, ledger, "R00.png", "R01.png", "readback.json")
    code, report, index = check(folder, ledger)
    assert code == 1 and index == [] and {c for c, _ in found(report)} == {"TRANSFORM_INVALID"}


def test_swapped_file_names_break_both_chains(batch, tmp_path):
    """README 第 10 步的负例。"""
    folder, ledger = batch
    a, b = (folder / "R00.png").read_bytes(), (folder / "R01.png").read_bytes()
    (folder / "R00.png").write_bytes(b)
    (folder / "R01.png").write_bytes(a)
    code, report, index = check(folder, ledger)
    assert code == 1 and index == [] and [("DIGEST_MISMATCH", f"/views/{r}/image_sha256") in found(report) for r in ("R00", "R01")] == [True] * 2
    assert [run("trace", folder, ledger, folder / f"{r}.png") for r in ("R00", "R01")] == [1, 1]


def test_same_image_for_both_is_caught(batch):
    folder, ledger = batch
    shutil.copy(folder / "R00.png", folder / "R01.png")
    edit(folder / "readback.json", lambda d: d["views"]["R01"].update(image_sha256=d["views"]["R00"]["image_sha256"]))
    reseal(folder, ledger, "R01.png", "readback.json")
    code, report, _ = check(folder, ledger)  # 量点仍是原来的，只能靠比较图面发现
    assert code == 1 and ("COMPARISON_INVALID", "/image") in found(report)


@pytest.mark.parametrize("change, field", [
    (lambda d: d["views"]["R01"].update(objects=12), "/views/R01/objects"),
    (lambda d: d["views"]["R01"]["description"].update(export_batch="GP-OTHER"), "/views/R01/description"),
    (lambda d: d["views"]["R01"]["description"].update(rhino_version="8"), "/views/R01/description"),
    (lambda d: d["views"]["R01"].update(description=d["views"]["R00"]["description"]), "/views/R01/description/view_name"),
    (lambda d: d["views"].pop("R01"), "/views/R01"),
    (lambda d: d.update(export_batch="GP-OTHER"), "/export_batch"),
    (lambda d: d["runs"].reverse(), "/runs"),
    (lambda d: d["runs"][1].update(origin="host"), "/origin"),
    (lambda d: d["runs"][1].update(rhino_version="8"), "/views/R01/description"),
    (lambda d: d["views"]["R01"].pop("objects"), None),
])
def test_inconsistent_readback_is_rejected(batch, change, field):
    folder, ledger = batch
    edit(folder / "readback.json", change)
    reseal(folder, ledger, "readback.json")
    code, report, _ = check(folder, ledger)
    assert code == 1 and report["status"] == "rejected" and field in {f for _, f in found(report)}


@pytest.mark.parametrize("change", [
    lambda d: d["scripts"].update({"R06c/export_pair.py": "0" * 64}), lambda d: d["scripts"].pop("R06b/gh_host.py"),
])
def test_unknown_script_is_not_complete(batch, change):
    folder, ledger = batch
    edit(folder / "readback.json", change)
    reseal(folder, ledger, "readback.json")
    code, report, index = check(folder, ledger)
    assert code == 1 and report["status"] == "pending" and index == []


@pytest.mark.parametrize("change", [lambda p: [x + 50 for x in p], lambda p: None])
def test_host_points_are_compared(batch, change):
    folder, ledger = batch
    edit(folder / "readback.json", lambda d: d["views"]["R00"].update(host_points=[change(p) for p in d["views"]["R00"]["host_points"]]))
    reseal(folder, ledger, "readback.json")
    code, report, index = check(folder, ledger)
    assert code == 1 and report["status"] == "pending" and [e["run"] for e in index] == ["R01"]


@pytest.mark.parametrize("name", ["R00.png", "R01.3dm", "readback.json"])
def test_ledger_must_list_every_file(batch, name):
    folder, ledger = batch
    edit(ledger, lambda d: d["files"].pop(name))
    code, report, _ = check(folder, ledger)
    assert code == 1 and report["status"] == "pending"


@pytest.mark.parametrize("name, data", [("R00.png", b"broken"), ("readback.json", b"{"), ("readback.json", b"[]"), ("measured.json", b"[]")])
def test_broken_files_are_reported(batch, name, data):
    folder, ledger = batch
    (folder / name).write_bytes(data)
    assert run("check", folder, ledger) == 1
    assert v.read(folder / "result/report.json")["status"] == "rejected"


def test_outputs_of_an_earlier_check_do_not_linger(batch):
    folder, ledger = batch
    assert check(folder, ledger)[0] == 0 and (folder / "result/R01.normalized.png").exists()
    (folder / "R01.png").unlink()
    check(folder, ledger)
    assert not (folder / "result/R01.normalized.png").exists() and (folder / "result/R00.normalized.png").exists()


def test_synthetic_run_is_not_accepted_as_host_evidence(batch):
    folder, ledger = batch
    assert preview.main(["check", str(folder), str(ledger)]) == 1
    assert found(v.read(folder / "result/report.json")) == [("SOURCE_MISMATCH", "/origin")] * 2


# ---- 不碰来源不明的东西 ----

def tree(folder):
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("ledger_present", [True, False])
def test_check_writes_only_in_its_own_folder(batch, ledger_present):
    folder, ledger = batch
    for name in ("outside.normalized.png", "R00.normalized.png", "report.json", "index.json", "records.json"):
        (folder / name).write_bytes(b"mine")
    if not ledger_present:
        ledger.unlink()
    before = tree(folder)
    for _ in range(2):  # 第二次会替换自己上次的产出
        assert run("check", folder, ledger) == (0 if ledger_present else 1)
    after = tree(folder)
    assert {k: after[k] for k in before} == before and all(Path(k).parts[0] == "result" for k in after.keys() - before.keys())


@pytest.mark.parametrize("change", [
    lambda d: (d / "outside.normalized.png").write_bytes(b"mine"), lambda d: (d / "report.json").write_bytes(b"mine"),
    lambda d: (d / "manifest.json").unlink(), lambda d: (d / "manifest.json").write_bytes(b"[]"),
    lambda d: v.write(d / "manifest.json", {"files": {"../R00.png": "0"}}), lambda d: (d / "子文件夹").mkdir(),
])
def test_unknown_files_among_the_products_are_kept(batch, capsys, change):
    folder, ledger = batch
    assert run("check", folder, ledger) == 0
    change(folder / "result")
    before = tree(folder)
    capsys.readouterr()
    assert run("check", folder, ledger) == 1
    assert tree(folder) == before and "没有写入" in json.loads(capsys.readouterr().out)["not_written"]


@pytest.mark.parametrize("shot", [0, 1])
@pytest.mark.parametrize("what", ["外来", "隐藏"])
def test_foreign_object_is_kept_and_stops_the_export(monkeypatch, r06b, tmp_path, shot, what):
    docs = []

    def add(n, viewport, doc):
        if n == shot:
            docs.append((doc, len(doc.shapes), set(doc.Objects.gone)))
            doc.shapes.append(what)
    with pytest.raises(RuntimeError, match="没有删除任何物件"):
        export(monkeypatch, r06b, tmp_path, before_shot=add)
    (doc, added, gone), = docs  # 之后没有再截图
    assert added not in doc.Objects.gone and doc.Objects.gone == gone
    assert not (tmp_path / "导出" / "readback.json").exists()


def test_object_added_while_solving_is_kept(monkeypatch, r06b, tmp_path):
    docs = []

    def add(gdoc):
        docs[0].shapes.append("外来")
    install = fake_pair.install
    monkeypatch.setattr(fake_pair, "install", lambda *a, **k: docs.append(install(*a, **k)))
    with pytest.raises(RuntimeError, match="没有删除任何物件"):
        export(monkeypatch, r06b, tmp_path, tweak=add)
    assert docs[0].shapes == ["外来"] and not docs[0].Objects.gone


@pytest.mark.parametrize("change", [
    lambda d: d["runs"][0].update(run="other"), lambda d: d["runs"][1].update(run="../R01"), lambda d: d["runs"].reverse(),
    lambda d: d["runs"].append(d["runs"][1]), lambda d: d["runs"].pop(), lambda d: d["runs"][1].update(run="R00"),
    lambda d: d["runs"][0].update(definition="../other.ghx"), lambda d: d["runs"][0].update(bake=False), lambda d: d.update(format="x"),
    lambda d: d.update(definition_sha256="0" * 64), lambda d: d.update(runs=None), lambda d: d.pop("component_guids"),
])
def test_unexpected_request_stops_before_anything_happens(monkeypatch, r06b, tmp_path, change):
    folder = tmp_path / "导出"
    preview.prepare(folder, r06b, "synthetic")
    edit(folder / "request.json", change)
    before = tree(tmp_path)
    doc = fake_pair.install(monkeypatch)
    with pytest.raises((ValueError, RuntimeError)):
        export_pair.run(str(folder))
    assert tree(tmp_path) == before and doc.shapes == [] and doc.layers == []


# ---- 准备 ----

def test_prepare_needs_an_accepted_r06b_result(r06b, tmp_path):
    with pytest.raises(ValueError, match="not_as_expected"):
        preview.prepare(tmp_path / "a", r06b)  # 替身结果不能当宿主证据
    copy = tmp_path / "r06b"
    shutil.copytree(r06b, copy)
    edit(copy / "readback.json", lambda d: d.update(script_sha256=None))
    with pytest.raises(ValueError, match="unknown"):
        preview.prepare(tmp_path / "a", copy, "synthetic")
    assert not (tmp_path / "a").exists()
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "旧文件").touch()
    with pytest.raises(ValueError, match="空文件夹"):
        preview.prepare(tmp_path / "b", r06b, "synthetic")


def test_request_changes_height_only(r06b, tmp_path):
    preview.prepare(tmp_path / "a", r06b, "synthetic")
    first, second = (r["values"] for r in v.read(tmp_path / "a" / "request.json")["runs"])
    assert {k for k in first if first[k] != second[k]} == {"层高"}

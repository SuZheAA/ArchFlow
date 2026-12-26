"""R06b 自测。宿主是手写替身，读回记录和参数都是自造的，没有运行 Rhino 或 Grasshopper。"""
import csv
import importlib.util
import json
from pathlib import Path

import pytest

from packages.B.R06b import fake_gh, gh_host, variant as v

ROOT = Path(__file__).parents[3]
PREP = ROOT / "packages/B/W710-Prep"


def table(name):
    with open(PREP / name, encoding="utf-8-sig", newline="") as f:
        return {r.get("case") or r["nickname"]: r for r in csv.DictReader(f)}


SOLVE, READBACK = table("gh-solve.csv"), table("gh-readback.csv")
VALUES = {k: json.loads(r["values_json"]) for k, r in SOLVE.items()}


def edit(folder, change):
    data = v.read(folder / "readback.json")
    change(data["runs"])
    v.write(folder / "readback.json", data)


def recheck(folder):
    return v.main(["check", str(folder), "--synthetic"])


def go(monkeypatch, folder, **host):
    """走完 prepare、宿主脚本、check，返回（退出码，报告，Variant 数组，烘焙图层）。"""
    assert v.main(["prepare", str(folder)]) == 0
    doc = fake_gh.install(monkeypatch, **host)
    gh_host.run(str(folder))
    # 脚本固定写 host，替身跑出的记录在这里改标，免得混作宿主证据
    edit(folder, lambda runs: [r.update(origin="synthetic") for r in runs])
    code = recheck(folder)
    return code, v.read(folder / "report.json"), v.read(folder / "variants.json"), doc.layers


# ---- 与既有资料一致 ----

def test_cases_and_geometry_match_the_prepared_table():
    for case, change in v.CASES:
        values = {**v.BASE, **change}
        assert values == VALUES[case]
        assert v.mp.digest(v.parameters(values)) == SOLVE[case]["parameters_sha256"]
    for case, row in SOLVE.items():
        assert v.expected(VALUES[case]) == json.loads(row["geometry_json"])


def test_wiring_matches_the_prepared_component_list():
    rows = table("gh-components.csv")
    ours = {nick: (name, tab, sources) for nick, name, tab, sources in gh_host.COMPONENTS}
    assert ours.pop("ONE") == ("Number", "Params", []) and ours.keys() == rows.keys()
    for nick, (name, tab, sources) in ours.items():
        assert (name, tab) == (rows[nick]["component"], rows[nick]["tab"])
        wires = [w.split("<")[1] for w in rows[nick]["wires"].split(";") if w]
        wanted = [w.split(".")[0] + (":1" if w.endswith(".PartialResults") else "") for w in wires]
        assert [s for s in sources if s != "ONE"] == wanted


@pytest.mark.parametrize("case", READBACK)
def test_prepared_readbacks_are_judged_as_expected(case):
    row = READBACK[case]
    record, base = json.loads(row["readback_json"]), json.loads(READBACK["B01"]["readback_json"])
    error = v.judge(record, VALUES[row["request"]])
    assert (error is None) == (row["solve_expected"] == "succeeded")
    if error is None and row["compare_with_B01"]:
        error, _ = v.compare(base, record)
        assert (error is None) == (row["compare_with_B01"] == "accept")
    if error:
        assert (error["code"], error["field"]) == (row["code"], row["field"])


# ---- 完整流程 ----

def test_full_run(monkeypatch, tmp_path):
    code, report, variants, layers = go(monkeypatch, tmp_path)
    assert code == 0 and report["status"] == "as_expected"
    rows = report["runs"]
    assert [r["case"] for r in rows] == [c for c, _ in v.CASES] + ["缺件"]
    assert [r["changed"] for r in rows[:3]] == [[], ["层高"], ["进深轴距"]]
    assert layers == ["ARCHFLOW_R00", "ARCHFLOW_R01"] and rows[1]["baked"]
    # 改回基准：几何与基准相同，但不能当作变体对照
    assert rows[-2]["comparison_error"]["field"] == "/inputs" and rows[-2]["changed"] == []
    # 缺件：指明组件，当前变体仍是上一个有效的
    assert rows[-1]["result"] == "COMPONENT_MISSING" and "LEVELS：Series" in rows[-1]["error"]["message"]
    assert rows[-1]["current_variant_id"] == rows[-2]["variant_id"]
    assert variants[-1]["solve"]["status"] == "failed" and variants[-1]["solve"]["error"]["field"] == "/definition/components"
    record = v.read(tmp_path / "readback.json")["runs"][-1]
    assert record["state"] is record["inputs"] is record["geometry"] is None


def test_variants_satisfy_the_contract(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("if_check", ROOT / "contracts/v1/check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    variants = go(monkeypatch, tmp_path)[2]
    project = {**next(r for r in v.read(ROOT / "contracts/v1/examples/valid.json")["records"] if r["contract"] == "project"),
               "project_id": "prj_r06bsample01"}
    assert check.validate([project, *variants]) == []
    variants[1]["changed_parameters"] = []
    assert [c for c, _ in check.validate([project, *variants])] == ["VARIANT_DIFF_MISMATCH"]


# ---- 宿主侧的失败 ----

def nick(gdoc, name):
    return next(o for o in gdoc.objects if o.NickName == name)


def test_absent_native_component_stops_before_building(monkeypatch, tmp_path):
    code, report, variants, _ = go(monkeypatch, tmp_path, absent=["Series"])
    assert code == 1 and report["problems"] == ["缺少组件：LEVELS：Series"] and variants == []
    assert not (tmp_path / "definition.ghx").exists()


def test_ambiguous_component_is_not_guessed(monkeypatch, tmp_path):
    code, report, _, _ = go(monkeypatch, tmp_path, duplicated=["Brep"])
    assert code == 1 and report["problems"] == ["有多个同名组件：OUT_MASS：Brep"]


def warn(gdoc):
    nick(gdoc, "X_LINE").messages = [("Warning", "示例警告")]


def stuck(gdoc):
    nick(gdoc, "IN_HEIGHT").volatile.data = [3000.0]


def extra_null(gdoc):
    nick(gdoc, "OUT_X").volatile.data.append(None)


def rounded(gdoc):
    # 包围盒不变，切掉一角
    nick(gdoc, "OUT_LEVEL").volatile.data = [
        fake_gh.Curve(c.points[0], c.points[1], (c.points[2][0], 5000, c.points[2][2]), (5000, *c.points[2][1:]), *c.points[3:])
        for c in nick(gdoc, "OUT_LEVEL").volatile.data]


def two_boxes(gdoc):
    nick(gdoc, "OUT_MASS").volatile.data *= 2


def crash(gdoc):
    raise ValueError("示例")


@pytest.mark.parametrize("host, code, field", [
    ({"locked": True}, "HOST_FAILED", "/solver_enabled"),
    ({"unit": "Meters"}, "PARAMETER_INVALID", "/unit"),
    ({"tweak": warn}, "HOST_FAILED", "/messages"),
    ({"tweak": crash}, "HOST_FAILED", "/state"),
    ({"tweak": extra_null}, "HOST_FAILED", "/geometry/x_lines"),
    ({"tweak": rounded}, "HOST_FAILED", "/geometry/levels"),
    ({"tweak": two_boxes}, "HOST_FAILED", "/geometry/mass"),
])
def test_host_faults_are_reported(monkeypatch, tmp_path, host, code, field):
    exit_code, report, variants, _ = go(monkeypatch, tmp_path, **host)
    assert exit_code == 1 and report["status"] == "not_as_expected"
    assert (report["runs"][0]["error"]["code"], report["runs"][0]["error"]["field"]) == (code, field)
    assert report["runs"][0]["current_variant_id"] is None and len(variants) == len(v.CASES) + 1


def test_unwritten_parameter_is_caught_and_the_base_is_kept(monkeypatch, tmp_path):
    _, report, _, _ = go(monkeypatch, tmp_path, tweak=stuck)
    rows = report["runs"]
    assert rows[0]["ok"] and rows[1]["error"]["field"] == "/inputs/层高"
    assert rows[1]["current_variant_id"] == rows[0]["variant_id"]


def test_occupied_document_or_folder_is_refused(monkeypatch, tmp_path):
    v.main(["prepare", str(tmp_path)])
    fake_gh.install(monkeypatch, objects=1)
    with pytest.raises(RuntimeError, match="空白"):
        gh_host.run(str(tmp_path))
    (tmp_path / "旧文件").touch()
    with pytest.raises(RuntimeError, match="只有 request.json"):
        gh_host.run(str(tmp_path))


# ---- 收回文件后的核对 ----

@pytest.mark.parametrize("name, status", [
    ("definition.ghx", "not_as_expected"), ("missing.ghx", "not_as_expected"), ("request.json", "rejected"),
])
def test_files_changed_after_the_run_are_caught(monkeypatch, tmp_path, name, status):
    go(monkeypatch, tmp_path)
    (tmp_path / name).write_bytes((tmp_path / name).read_bytes() + b" ")
    assert recheck(tmp_path) == 1
    assert v.read(tmp_path / "report.json")["status"] == status


@pytest.mark.parametrize("change, field", [
    (lambda r: r.update(baked=None), "/baked"),
    (lambda r: r["baked"]["x_lines"].pop(), "/baked/x_lines"),
])
def test_bake_evidence_is_required_and_checked(monkeypatch, tmp_path, change, field):
    go(monkeypatch, tmp_path)
    edit(tmp_path, lambda runs: change(runs[1]))
    assert recheck(tmp_path) == 1
    assert v.read(tmp_path / "report.json")["runs"][1]["error"]["field"] == field


@pytest.mark.parametrize("row, change, field", [
    (-1, lambda r, first: r["definition_sha256"].update(after="0" * 64), "/definition_sha256"),
    (-1, lambda r, first: r["definition_sha256"].update(first["definition_sha256"]), "/definition_sha256"),
    (-1, lambda r, first: r.update(definition="definition.ghx"), "/definition"),
    (-1, lambda r, first: r.update(origin="host"), "/origin"),
    (-1, lambda r, first: r.update(missing_components=["MASS：Box 2Pt"]), "/missing_components"),
    (-1, lambda r, first: r.update(state="PostProcess"), "/state"),
    (-1, lambda r, first: r.update(inputs=first["inputs"]), "/inputs"),
    (-1, lambda r, first: r.update(geometry=first["geometry"]), "/geometry"),
    (-1, lambda r, first: r.update(baked=first["baked"]), "/baked"),
    (0, lambda r, first: r.update(definition="missing.ghx"), "/definition"),
    (0, lambda r, first: r.update(origin="host"), "/origin"),
])
def test_evidence_is_checked_on_every_row(monkeypatch, tmp_path, row, change, field):
    """每次只改一处。缺件那一行也不能因为本来就预期失败而跳过核对。"""
    assert go(monkeypatch, tmp_path)[0] == 0
    edit(tmp_path, lambda runs: change(runs[row], runs[0]))
    assert recheck(tmp_path) == 1
    report = v.read(tmp_path / "report.json")
    assert report["status"] == "not_as_expected" and report["runs"][row]["error"]["field"] == field


def test_missing_definition_file_must_be_present(monkeypatch, tmp_path):
    go(monkeypatch, tmp_path)
    (tmp_path / "missing.ghx").unlink()
    assert recheck(tmp_path) == 1
    assert v.read(tmp_path / "report.json")["runs"][-1]["error"]["field"] == "/definition"


def test_synthetic_run_is_not_accepted_as_host_evidence(monkeypatch, tmp_path):
    go(monkeypatch, tmp_path)
    assert v.main(["check", str(tmp_path)]) == 1
    report = v.read(tmp_path / "report.json")
    assert report["origin"] == "host" and {r["error"]["field"] for r in report["runs"]} == {"/origin"}


def test_report_tells_whether_the_script_is_the_reviewed_one(monkeypatch, tmp_path):
    assert go(monkeypatch, tmp_path)[1]["script"] == "same"
    data = v.read(tmp_path / "readback.json")
    for digest, script in (("0" * 64, "different"), (None, "unknown")):
        v.write(tmp_path / "readback.json", {**data, "script_sha256": digest})
        recheck(tmp_path)
        assert v.read(tmp_path / "report.json")["script"] == script


def test_bad_parameters_never_reach_the_host():
    with pytest.raises(ValueError, match="/parameters/2/value"):
        v.make_request([("坏", {**v.BASE, v.H: 0})])

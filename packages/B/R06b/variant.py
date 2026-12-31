"""R06b 离线部分：生成变体请求，核对宿主读回，产出 IF 1.0.1 的 Variant 记录。

python -B -m packages.B.R06b.variant prepare <空文件夹>
python -B -m packages.B.R06b.variant check <文件夹>
判定次序见 README.md。不调用 Rhino 或 Grasshopper。
"""
import argparse
from hashlib import sha256
from itertools import accumulate
import json
import math
from pathlib import Path

from packages.B.R06a import morph_params as mp
from packages.B.R06b import gh_host

SPEC = json.loads(Path(__file__).with_name("spec.json").read_text("utf-8"))
X, Y, H, N = (s["name"] for s in SPEC)
SCRIPT = Path(gh_host.__file__)
MISSING = [f"{nick}：{name}" for nick, name, _, _ in gh_host.COMPONENTS if nick == gh_host.BROKEN]  # 缺件试验应当缺的组件
TOL = 0.001  # 毫米，暂定，待真实宿主实测
BASE = {X: [3600, 3600, 4200], Y: [4500, 5100], H: 3000, N: 2}
# 编号与 W710-Prep 的 gh-solve.csv 一致，每次只相对 G0 改一项，最后改回 G0
CASES = [("G0", {}), ("G1", {H: 3300}), ("G8", {Y: [4500, 4800]}), ("G2", {N: 3}), ("G3", {X: [3600, 4200, 3600]}),
         ("G9", {X: [3600, 3600, 4200, 3000]}), ("G10", {H: 3000.5}), ("G11", {H: 4500}), ("G12", {N: 1}),
         ("G13", {Y: [5100, 4500]}), ("G0", {})]


def parameters(values):
    """经 R06a 校验的参数数组。不合格时抛出 ValueError，附全部错误。"""
    out, errors = mp.build(SPEC, [{"name": s["name"], "unit": s["unit"], "value": values.get(s["name"])} for s in SPEC])
    if errors:
        raise ValueError(errors)
    return out


def make_request(cases):
    """cases 为 [(标签, 参数值)]，第一项是基准。末尾自动加一次缺件试验。"""
    runs = []
    for label, values in [*cases, ("缺件", cases[0][1])]:
        broken = label == "缺件"
        runs.append({"run": f"R{len(runs):02}", "case": label, "values": {p["name"]: p["value"] for p in parameters(values)},
                     "definition": "missing.ghx" if broken else "definition.ghx", "bake": len(runs) < 2 and not broken,
                     "expect": "COMPONENT_MISSING" if broken else "succeeded"})
    return {"format": "archflow-gh-request/1", "runs": runs}


def expected(values):
    """定义应当生成的几何，由参数直接算出，不看 GH 的接线。"""
    xs, ys = [0, *accumulate(values[X])], [0, *accumulate(values[Y])]
    w, d = xs[-1], ys[-1]
    return {"x_lines": [[x, 0, 0, x, d, 0] for x in xs], "y_lines": [[0, y, 0, w, y, 0] for y in ys],
            "levels": [[0, 0, w, d, k * values[H]] for k in range(values[N] + 1)], "mass": [0, 0, 0, w, d, values[H] * values[N]]}


def near(a, b):
    return (isinstance(a, list) and len(a) == len(b)
            and all(type(p) in (int, float) and math.isfinite(p) and abs(p - q) <= TOL for p, q in zip(a, b)))


def same_shapes(actual, wanted, lines):
    """个数相等且能一一对应。先后不计，线的起止方向也不计。"""
    if not isinstance(actual, list) or len(actual) != len(wanted):
        return False
    left = list(actual)
    for w in wanted:
        hit = next((a for a in left if near(a, w) or lines and near(a, w[3:] + w[:3])), None)
        if hit is None:
            return False
        left.remove(hit)
    return True


def fail(code, field, message):
    return {"code": code, "field": field, "message": message, "stage": "host", "retryable": False}


def same_value(a, b):
    if isinstance(b, list):
        return isinstance(a, list) and len(a) == len(b) and all(map(same_value, a, b))
    return type(a) in (int, float) and a == b


def judge(record, values):
    """单版是否解算成功。返回第一个问题，成功时为 None。"""
    if record["solver_enabled"] is not True:
        return fail("HOST_FAILED", "/solver_enabled", "求解器未启用")
    if record["missing_components"]:
        return fail("COMPONENT_MISSING", "/missing_components", ("缺少组件：" + "、".join(record["missing_components"]))[:4000])
    if record["state"] != "PostProcess":
        return fail("HOST_FAILED", "/state", "求解没有完成")
    if record["messages"]:
        return fail("HOST_FAILED", "/messages", "组件有错误或警告")
    if record["definition_sha256"]["before"] != record["definition_sha256"]["after"]:
        return fail("DIGEST_MISMATCH", "/definition_sha256", "运行中定义文件被改动")
    if record["unit"] != "mm":
        return fail("PARAMETER_INVALID", "/unit", "Rhino 文档单位不是毫米")
    for name in (X, Y, H, N):
        if not same_value((record["inputs"] or {}).get(name), values[name]):
            return fail("PARAMETER_INVALID", f"/inputs/{name}", "读回值与请求不同")
    want = expected(values)
    for source in ("geometry", "baked"):
        if source == "baked" and record.get("baked") is None:
            continue  # 只有部分变体要求烘焙，是否缺烘焙由 check 核对
        got = record[source] or {}
        for f in ("x_lines", "y_lines", "levels", "mass"):
            ok = near(got.get(f), want[f]) if f == "mass" else same_shapes(got.get(f), want[f], f != "levels")
            if not ok:
                return fail("HOST_FAILED", f"/{source}/{f}", "几何与参数不符")
    return None


def compare(base, other):
    """两版能否作单变量对照。两版须先各自通过 judge。返回（错误或 None，改动的参数名）。"""
    changed = [n for n in (X, Y, H, N) if base["inputs"][n] != other["inputs"][n]]
    for f in ("definition_sha256", "rhino_version", "grasshopper_version", "geometry_from"):
        if base[f] != other[f]:
            return fail("COMPARISON_INVALID", f"/{f}", "两版不同，不能对照"), changed
    if len(changed) != 1:
        return fail("COMPARISON_INVALID", "/inputs", f"须恰有一项参数不同，实际 {len(changed)} 项"), changed
    return None, changed


def evidence(run, record, digests, origin):
    """这一行记录是否可信，与求解成败无关，因此预期失败的行也要核对。返回第一个问题或 None。"""
    if record["origin"] != origin:
        return fail("SOURCE_MISMATCH", "/origin", "记录来源不符")
    if record["definition"] != run["definition"] or run["definition"] not in digests:
        return fail("SOURCE_MISMATCH", "/definition", "定义名称与请求不同，或文件不存在")
    seen = record["definition_sha256"]
    if not seen["before"] == seen["after"] == digests[run["definition"]]:
        return fail("DIGEST_MISMATCH", "/definition_sha256", "运行前、运行后与此刻的定义文件不全相同")
    if run["expect"] == "COMPONENT_MISSING" and record["missing_components"] != MISSING:
        return fail("HOST_FAILED", "/missing_components", "缺件试验缺的不是预期的组件")
    if record["missing_components"] or record["solver_enabled"] is not True:
        for f in ("state", "inputs", "geometry", "baked"):
            if record[f] is not None:
                return fail("HOST_FAILED", f"/{f}", "没有求解，却留有求解结果")
    return None


def script_source(recorded):
    """运行的脚本是否就是本检出中的那一份。换行符不同视为相同。"""
    if recorded is None:
        return "unknown"
    text = SCRIPT.read_bytes().replace(b"\r\n", b"\n")
    return "same" if recorded in {sha256(t).hexdigest() for t in (text, text.replace(b"\n", b"\r\n"))} else "different"


def variant_error(error):
    """把读回记录中的位置换成 Variant 记录中的位置，没有对应字段的留空。"""
    if error is None:
        return None
    field = {"/missing_components": "/definition/components", "/definition_sha256": "/definition/sha256",
             "/definition": "/definition/name"}.get(error["field"])
    if error["field"].startswith("/inputs/"):
        field = f"/parameters/{[s['name'] for s in SPEC].index(error['field'][8:])}/value"
    return {**error, "field": field, "message": f"{error['message']}（{error['field']}）"}


def review(request, readback, digests, project_id, origin="host"):
    """核对整批，返回（报告，Variant 数组）。digests 是文件夹中各文件此刻的摘要。

    origin 只在自测时改为 synthetic。替身跑出的记录默认不能当作宿主证据。
    """
    problems, rows, variants = [], [], []
    if readback["request_sha256"] != digests.get("request.json"):
        problems.append("读回对应的不是这份请求")
    for p in readback["build_problems"]:
        problems.append(f"{'缺少' if not p['guids'] else '有多个同名'}组件：{p['nickname']}：{p['name']}")
    if not readback["build_problems"] and [r["run"] for r in readback["runs"]] != [r["run"] for r in request["runs"]]:
        problems.append("读回次数或次序与请求不同")
    if problems:
        return {"status": "rejected", "problems": problems, "runs": []}, []

    batch, current = digests["readback.json"], None
    base, base_values, base_ok = readback["runs"][0], request["runs"][0]["values"], False
    for run, record in zip(request["runs"], readback["runs"]):
        params = parameters(run["values"])
        error = evidence(run, record, digests, origin) or judge(record, run["values"])
        if error is None and run["bake"] and record["baked"] is None:
            error = fail("HOST_FAILED", "/baked", "缺少烘焙读回")
        variant_id = "var_" + sha256(f"{batch}/{run['run']}".encode()).hexdigest()[:16]
        first = not variants
        comparison, changed = None, []
        if first:
            base_ok = error is None
        elif error is None:
            comparison, changed = compare(base, record) if base_ok else (fail("COMPARISON_INVALID", "/base", "基准没有解算成功"), [])
        if error is None:
            current = variant_id  # 失败时保留上一个有效变体
        got = "succeeded" if error is None else error["code"]
        # 与基准参数相同的一次用来证明没有残留，本来就不能作对照
        repeat = not first and run["values"] == base_values
        ok = got == run["expect"] and (comparison is None or repeat and base_ok and comparison["field"] == "/inputs" and not changed)
        rows.append({"run": run["run"], "case": run["case"], "variant_id": variant_id, "result": got, "expected": run["expect"], "ok": ok,
                     "error": error, "comparison_error": comparison, "changed": changed, "current_variant_id": current,
                     "baked": record["baked"] is not None, "messages": record["messages"]})
        variants.append({
            "contract": "variant", "contract_version": "1.0", "variant_id": variant_id, "project_id": project_id,
            "definition": {"name": run["definition"], "sha256": record["definition_sha256"]["before"],
                           "rhino_version": record["rhino_version"], "grasshopper_version": record["grasshopper_version"],
                           # 全部是原生组件，合记为一项，与“没有检查”区分
                           "components": [{"name": "Grasshopper", "version": record["grasshopper_version"]}]},
            "parameters": params, "parameters_sha256": mp.digest(params),
            "base_variant_id": None if first else variants[0]["variant_id"],
            "changed_parameters": [n for n in (X, Y, H, N) if run["values"][n] != base_values[n]],
            "solve": {"status": "succeeded" if error is None else "failed", "error": variant_error(error),
                      "solved_at": record["recorded_at"] if error is None else None},
            "created_at": record["recorded_at"]})
    status = "as_expected" if all(r["ok"] for r in rows) else "not_as_expected"
    return {"status": status, "problems": [], "origin": origin, "script": script_source(readback["script_sha256"]), "rhino_version": readback["rhino_version"],
            "grasshopper_version": readback["grasshopper_version"], "runs": rows}, variants


def read(path):
    return json.loads(path.read_text("utf-8"))


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", "utf-8", newline="\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("prepare", "check"))
    ap.add_argument("folder", type=Path)
    ap.add_argument("--project", default="prj_r06bsample01", help="写入 Variant 的项目编号")
    ap.add_argument("--synthetic", action="store_true", help="仅供自测，核对替身跑出的记录")
    args = ap.parse_args(argv)
    if args.action == "prepare":
        args.folder.mkdir(parents=True, exist_ok=True)
        if any(args.folder.iterdir()):
            ap.error("请使用空文件夹")
        write(args.folder / "request.json", make_request([(label, {**BASE, **change}) for label, change in CASES]))
        return 0
    digests = {p.name: sha256(p.read_bytes()).hexdigest() for p in args.folder.iterdir() if p.is_file()}
    report, variants = review(read(args.folder / "request.json"), read(args.folder / "readback.json"), digests, args.project,
                              "synthetic" if args.synthetic else "host")
    write(args.folder / "report.json", report)
    write(args.folder / "variants.json", variants)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if report["status"] == "as_expected" else 1


if __name__ == "__main__":
    raise SystemExit(main())

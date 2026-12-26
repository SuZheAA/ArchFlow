#! python3
"""在 Rhino 8、9 中运行：用原生组件搭出 GH 定义，逐个写入变体参数，求解并读回几何。

步骤见 README.md。判定不在这里做，这里只如实记录，由 variant.py 离线核对。尚未在真实 Rhino 中运行过。
"""
import datetime
import hashlib
import json
import math
import os
import traceback

TOL = 0.001  # 毫米
INPUTS = [("IN_BAYS_X", "开间轴距"), ("IN_BAYS_Y", "进深轴距"), ("IN_HEIGHT", "层高"), ("IN_FLOORS", "层数")]
OUTPUTS = [("OUT_X", "x_lines"), ("OUT_Y", "y_lines"), ("OUT_LEVEL", "levels"), ("OUT_MASS", "mass")]
CONSTANTS = {"ZERO": [0], "ONE": [1]}
# 昵称、组件名、所在标签、按输入端次序的来源。来源写成“昵称”或“昵称:输出端序号”。
# 与 W710-Prep 的 gh-components.csv 一致，只是把 LEVEL_N 的加数 1 改成单独的参数 ONE
COMPONENTS = [
    ("IN_BAYS_X", "Number", "Params", []),
    ("IN_BAYS_Y", "Number", "Params", []),
    ("IN_HEIGHT", "Number", "Params", []),
    ("IN_FLOORS", "Integer", "Params", []),
    ("ZERO", "Number", "Params", []),
    ("ONE", "Number", "Params", []),
    ("X_SUM", "Mass Addition", "Maths", ["IN_BAYS_X"]),
    ("Y_SUM", "Mass Addition", "Maths", ["IN_BAYS_Y"]),
    ("X_AXES", "Merge", "Sets", ["ZERO", "X_SUM:1"]),
    ("Y_AXES", "Merge", "Sets", ["ZERO", "Y_SUM:1"]),
    ("TOTAL_H", "Multiplication", "Maths", ["IN_HEIGHT", "IN_FLOORS"]),
    ("LEVEL_N", "Addition", "Maths", ["IN_FLOORS", "ONE"]),
    ("LEVELS", "Series", "Sets", ["ZERO", "IN_HEIGHT", "LEVEL_N"]),
    ("X_A", "Construct Point", "Vector", ["X_AXES", "ZERO", "ZERO"]),
    ("X_B", "Construct Point", "Vector", ["X_AXES", "Y_SUM", "ZERO"]),
    ("Y_A", "Construct Point", "Vector", ["ZERO", "Y_AXES", "ZERO"]),
    ("Y_B", "Construct Point", "Vector", ["X_SUM", "Y_AXES", "ZERO"]),
    ("LEVEL_O", "Construct Point", "Vector", ["ZERO", "ZERO", "LEVELS"]),
    ("BOX_A", "Construct Point", "Vector", ["ZERO", "ZERO", "ZERO"]),
    ("BOX_B", "Construct Point", "Vector", ["X_SUM", "Y_SUM", "TOTAL_H"]),
    ("X_LINE", "Line", "Curve", ["X_A", "X_B"]),
    ("Y_LINE", "Line", "Curve", ["Y_A", "Y_B"]),
    ("LEVEL_PL", "XY Plane", "Vector", ["LEVEL_O"]),
    ("LEVEL_RECT", "Rectangle", "Curve", ["LEVEL_PL", "X_SUM", "Y_SUM"]),
    ("MASS", "Box 2Pt", "Surface", ["BOX_A", "BOX_B"]),
    ("OUT_X", "Curve", "Params", ["X_LINE"]),
    ("OUT_Y", "Curve", "Params", ["Y_LINE"]),
    ("OUT_LEVEL", "Curve", "Params", ["LEVEL_RECT"]),
    ("OUT_MASS", "Brep", "Params", ["MASS"]),
]
BROKEN = "LEVELS"  # 缺件试验中被换成未知编号的组件
UNKNOWN_GUID = "0f0e0d0c-0b0a-4908-8706-050403020100"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def real(x):
    """pythonnet 3 按接口类型返回对象，只露出接口成员。取回实际对象才能用 PersistentData、Params 等。"""
    return getattr(x, "__implementation__", x)


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


# ---- 搭建与存取定义 ----

def find_components(server):
    """按标签和名称找当前版本的原生组件，返回（昵称到代理的表，问题列表）。"""
    proxies = {}
    for p in server.ObjectProxies:
        p = real(p)
        if p.Obsolete or p.Kind.ToString() != "CompiledObject" or p.Exposure.ToString() == "hidden":
            continue
        d = real(p.Desc)
        proxies.setdefault((d.Category, d.Name), []).append(p)
    found, problems = {}, []
    for nick, name, tab, _ in COMPONENTS:
        hits = proxies.get((tab, name), [])
        if len(hits) == 1:
            found[nick] = hits[0]
        else:
            problems.append({"nickname": nick, "name": name, "tab": tab, "guids": [str(p.Guid) for p in hits]})
    return found, problems


def set_values(param, values):
    """写入持久数据。只改内存中的文档，不改定义文件。"""
    from Grasshopper.Kernel.Types import GH_Integer, GH_Number
    integer = param.Name == "Integer"
    param.PersistentData.Clear()
    for v in values:
        param.PersistentData.Append(GH_Integer(int(v)) if integer else GH_Number(float(v)))
    param.ExpireSolution(False)


def build(proxies, defaults):
    """返回（GH 文档，各组件的端口名）。端口名只供人工核对接线。"""
    import System.Drawing
    from Grasshopper.Kernel import GH_Document
    gdoc, objects, ports = GH_Document(), {}, {}
    for i, (nick, _, tab, sources) in enumerate(COMPONENTS):
        obj = real(proxies[nick].CreateInstance())
        require(obj is not None, "组件无法创建：" + nick)
        obj.CreateAttributes()
        obj.NickName = nick
        obj.Attributes.Pivot = System.Drawing.PointF(float(60 + 220 * (i // 6)), float(60 + 110 * (i % 6)))
        if tab != "Params":
            ports[nick] = {"in": [real(p).Name for p in obj.Params.Input], "out": [real(p).Name for p in obj.Params.Output]}
        for k, source in enumerate(sources):
            source, _, index = source.partition(":")
            source = objects[source]
            if hasattr(source, "Params"):
                source = real(source.Params.Output[int(index or 0)])
            (obj if tab == "Params" else real(obj.Params.Input[k])).AddSource(source)
        if nick in CONSTANTS or nick in defaults:
            set_values(obj, CONSTANTS.get(nick) or defaults[nick])
        require(gdoc.AddObject(obj, False, gdoc.ObjectCount), "组件无法加入文档：" + nick)
        objects[nick] = obj
    return gdoc, ports


def save(gdoc, path):
    from GH_IO.Serialization import GH_Archive
    archive = GH_Archive()
    require(archive.AppendObject(gdoc, "Definition"), "定义无法序列化")
    with open(path, "wb") as f:
        f.write(archive.Serialize_Xml().encode("utf-8"))


def load(path):
    from Grasshopper.Kernel import GH_Document
    from GH_IO.Serialization import GH_Archive
    archive, gdoc = GH_Archive(), GH_Document()
    with open(path, "rb") as f:
        require(archive.Deserialize_Xml(f.read().decode("utf-8")), "定义文件无法解析")
    # 缺组件时这里可能返回 False，所以不在此中止，交给 missing 判断
    return gdoc, bool(archive.ExtractObject(gdoc, "Definition"))


def break_definition(source, target, guid):
    """把一个组件的编号换成不存在的值，让 Grasshopper 自己遇到缺件。"""
    with open(source, "rb") as f:
        text = f.read().decode("utf-8")
    require(text.count(guid) == 1, "定义中应恰有一处 " + BROKEN + " 的组件编号")
    with open(target, "wb") as f:
        f.write(text.replace(guid, UNKNOWN_GUID).encode("utf-8"))


def missing(objects, server, guids):
    """对照搭建时登记的编号，列出缺少、被替换或本机没有的组件。不依赖占位符的具体表现。"""
    out = []
    for nick, name, _, _ in COMPONENTS:
        obj = objects.get(nick)
        if obj is None or str(obj.ComponentGuid) != guids[nick] or server.EmitObjectProxy(obj.ComponentGuid) is None:
            out.append(nick + "：" + name)
    return out


# ---- 读回 ----

def number(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        return None
    return x


def xyz(p):
    return [number(p.X), number(p.Y), number(p.Z)]


def items(param):
    """求解后的数据，空项保留为 None，这样个数不会变少。"""
    goo = [real(g) for g in real(param.VolatileData).AllData(False)]
    return [None if g is None else g.ScriptVariable() for g in goo]


def as_line(curve):
    if curve is None or not curve.IsLinear(TOL):
        return None
    return xyz(curve.PointAtStart) + xyz(curve.PointAtEnd)


def as_level(curve):
    if curve is None or not curve.IsClosed:
        return None
    box = curve.GetBoundingBox(True)
    a, b = xyz(box.Min), xyz(box.Max)
    # 包围盒看不出缺角或圆角，再核对周长
    if None in a + b or abs(b[2] - a[2]) > TOL or abs(curve.GetLength() - 2 * (b[0] - a[0] + b[1] - a[1])) > TOL:
        return None
    return a[:2] + b[:2] + [a[2]]


def as_box(brep):
    if brep is None:
        return None
    if not hasattr(brep, "GetVolume"):
        brep = brep.ToBrep()  # 烘焙后可能是拉伸体
    box = brep.GetBoundingBox(True)
    a, b = xyz(box.Min), xyz(box.Max)
    if None in a + b or not brep.IsSolid:
        return None
    volume = (b[0] - a[0]) * (b[1] - a[1]) * (b[2] - a[2])
    return a + b if abs(brep.GetVolume() - volume) <= 1e-6 * volume else None


def measure(shapes):
    """shapes 以 OUTPUTS 的字段名为键。读不成预期形状的项记为 None，由离线核对拒绝。"""
    mass = [as_box(b) for b in shapes["mass"]]
    return {"x_lines": [as_line(c) for c in shapes["x_lines"]], "y_lines": [as_line(c) for c in shapes["y_lines"]],
            "levels": [as_level(c) for c in shapes["levels"]], "mass": mass[0] if len(mass) == 1 else None}


def bake(doc, objects, layer_name):
    """烘焙到单独图层，再从 Rhino 文档里量，作为 GH 读回之外的第二份证据。"""
    import Rhino
    import System
    from System.Collections.Generic import List
    layer = Rhino.DocObjects.Layer()
    layer.Name = layer_name
    index = doc.Layers.Add(layer)
    require(index >= 0, "图层无法创建")
    shapes = {}
    for nick, field in OUTPUTS:
        attributes = Rhino.DocObjects.ObjectAttributes()
        attributes.LayerIndex = index
        ids = List[System.Guid]()
        objects[nick].BakeGeometry(doc, attributes, ids)
        shapes[field] = [doc.Objects.FindId(i).Geometry for i in ids]
    return measure(shapes)


# ---- 逐个变体 ----

def solve(doc, folder, run, gdoc, extracted, server, guids, versions):
    from Grasshopper.Kernel import GH_Document, GH_RuntimeMessageLevel, GH_SolutionMode
    path = os.path.join(folder, run["definition"])
    unit = doc.ModelUnitSystem.ToString()
    record = {"run": run["run"], "origin": "host", "geometry_from": "gh", "unit": "mm" if unit == "Millimeters" else unit,
              "definition": run["definition"], "definition_sha256": {"before": digest(path), "after": None},
              "extracted": extracted, "missing_components": [], "solver_enabled": bool(GH_Document.EnableSolutions),
              "state": None, "messages": [], "inputs": None, "geometry": None, "baked": None, "recorded_at": None}
    record.update(versions)
    try:
        objects = dict((real(o).NickName, real(o)) for o in gdoc.Objects)
        record["loaded"] = sorted([nick, type(o).__name__, str(o.ComponentGuid)] for nick, o in objects.items())
        record["missing_components"] = missing(objects, server, guids)
        if not extracted and not record["missing_components"]:
            record["messages"].append(["Error", "", "定义没有完整载入"])
        # 缺件或求解器关闭时不写参数、不求解，免得把旧结果当成新结果
        if record["solver_enabled"] and not record["missing_components"]:
            for nick, name in INPUTS:
                v = run["values"][name]
                set_values(objects[nick], v if isinstance(v, list) else [v])
            gdoc.Enabled = True
            gdoc.NewSolution(True, GH_SolutionMode.Silent)
            record["state"] = gdoc.SolutionState.ToString()
            for nick, _, _, _ in COMPONENTS:
                for level in ("Error", "Warning"):
                    for text in objects[nick].RuntimeMessages(getattr(GH_RuntimeMessageLevel, level)):
                        record["messages"].append([level, nick, str(text)])
            read = {}
            for nick, name in INPUTS:
                values = [number(v) for v in items(objects[nick])]
                read[name] = values if isinstance(run["values"][name], list) or len(values) != 1 else values[0]
            record["inputs"] = read
            record["geometry"] = measure(dict((field, items(objects[nick])) for nick, field in OUTPUTS))
            if run["bake"]:
                record["baked"] = bake(doc, objects, "ARCHFLOW_" + run["run"])
    except Exception as e:
        traceback.print_exc()
        record["state"] = None
        record["messages"].append(["Exception", "", type(e).__name__])
    record["definition_sha256"]["after"] = digest(path)
    record["recorded_at"] = now()
    return record


def run(folder):
    import clr
    import Rhino
    require(os.path.isfile(os.path.join(folder, "request.json")) and len(os.listdir(folder)) == 1, "文件夹中应当只有 request.json")
    with open(os.path.join(folder, "request.json"), "rb") as f:
        request = json.loads(f.read().decode("utf-8"))
    doc = Rhino.RhinoDoc.ActiveDoc
    require(doc is not None and doc.Objects.Count == 0, "请在空白的新文档中运行，以免改动已有模型")
    plugin = Rhino.RhinoApp.GetPlugInObject("Grasshopper")
    require(plugin is not None, "Grasshopper 没有载入")
    plugin.LoadEditor()
    clr.AddReference("System.Drawing")
    clr.AddReference("Grasshopper")
    clr.AddReference("GH_IO")
    import Grasshopper
    server = Grasshopper.Instances.ComponentServer
    require(server is not None, "Grasshopper 组件库没有就绪")
    versions = {"rhino_version": str(Rhino.RhinoApp.Version), "grasshopper_version": str(Grasshopper.Versioning.Version)}
    result = {"format": "archflow-gh-readback/1", "request_sha256": digest(os.path.join(folder, "request.json")),
              "script_sha256": digest(os.path.abspath(__file__)) if "__file__" in globals() else None, "build_problems": [], "ports": {}, "runs": []}
    result.update(versions)

    proxies, result["build_problems"] = find_components(server)
    if not result["build_problems"]:
        guids = dict((nick, str(p.Guid)) for nick, p in proxies.items())
        first = request["runs"][0]["values"]
        defaults = dict((nick, first[name] if isinstance(first[name], list) else [first[name]]) for nick, name in INPUTS)
        built, result["ports"] = build(proxies, defaults)
        save(built, os.path.join(folder, "definition.ghx"))
        built.Dispose()
        break_definition(os.path.join(folder, "definition.ghx"), os.path.join(folder, "missing.ghx"), guids[BROKEN])
        # 同一份定义只载入一次，依次改参，才能发现上一次的残留
        loaded = {}
        try:
            for r in request["runs"]:
                if r["definition"] not in loaded:
                    loaded[r["definition"]] = load(os.path.join(folder, r["definition"]))
                gdoc, extracted = loaded[r["definition"]]
                result["runs"].append(solve(doc, folder, r, gdoc, extracted, server, guids, versions))
        finally:
            for gdoc, _ in loaded.values():
                gdoc.Dispose()
    with open(os.path.join(folder, "readback.json"), "wb") as f:
        f.write(json.dumps(result, indent=1, sort_keys=True).encode("ascii"))
    print("已写入 readback.json，共 %d 次" % len(result["runs"]))


if __name__ == "__main__":
    target = os.environ.get("ARCHFLOW_GH_DIR")
    if not target:
        import rhinoscriptsyntax
        target = rhinoscriptsyntax.BrowseForFolder(message="选择只含 request.json 的文件夹")
    if target:
        run(target)

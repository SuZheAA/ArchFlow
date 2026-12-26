#! python3
"""在 Rhino 8、9 中运行：相机只设一次，依次求解两版参数，各存一份模型并截一张图。

步骤见 README.md。判定不在这里做，这里只如实记录，由 preview.py 离线核对。尚未在真实 Rhino 中运行过。
"""
import hashlib
import importlib.util
import json
import os
import traceback

TOOL = {"name": "archflow-export-pair", "version": "0.1"}
VIEW = "PERSP"
OUTPUTS = ("{}.png", "{}.3dm")
RUNS, DEFINITION = ["R00", "R01"], "definition.ghx"  # 文件名由此而来，请求不能改


def sibling(package, name):
    """按路径载入同一检出中的脚本，不经过 sys.modules，免得编辑器里留着旧版本。"""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), package, name + ".py")
    spec = importlib.util.spec_from_file_location("archflow_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with open(path, "rb") as f:
        return module, hashlib.sha256(f.read()).hexdigest()


def check_request(request):
    """批次名会用作文件名，所以须先核对请求，再读写任何别的文件。不符时抛出 ValueError。"""
    if not isinstance(request, dict) or request.get("format") != "archflow-pair-request/1":
        raise ValueError("请求格式版本不符")
    runs = request.get("runs")
    if not isinstance(runs, list) or not all(isinstance(r, dict) for r in runs) or [r.get("run") for r in runs] != RUNS:
        raise ValueError("请求须恰为 R00、R01 两次")
    if any(r.get("definition") != DEFINITION or r.get("bake") is not True or not isinstance(r.get("values"), dict) for r in runs):
        raise ValueError("两次都须使用 definition.ghx 并烘焙")
    if not isinstance(request.get("definition_sha256"), str) or not isinstance(request.get("component_guids"), dict):
        raise ValueError("请求缺少定义摘要或组件编号")


def present(doc):
    """文档中全部物件的编号。默认的遍历会略过隐藏物件和灯光，这里要算上。"""
    import Rhino
    settings = Rhino.DocObjects.ObjectEnumeratorSettings()
    settings.NormalObjects = settings.LockedObjects = settings.HiddenObjects = settings.IncludeLights = True
    settings.DeletedObjects = False
    return set(str(o.Id) for o in doc.Objects.GetObjectList(settings))


def corners(mass):
    """体块上四个角的标签和坐标，都在这个相机的轮廓上。前两个在地面，只改层高时不动。"""
    x0, y0, z0, x1, y1, z1 = mass
    return [("西南地面角", (x0, y0, z0)), ("东南地面角", (x1, y0, z0)), ("东南屋顶角", (x1, y0, z1)), ("西北屋顶角", (x0, y1, z1))]


def solve(doc, folder, run, gdoc, extracted, server, guids, versions, gh):
    """求解并烘焙。返回（记录，本次烘焙出的物件编号）。

    烘焙从 gh_host.solve 中分出来，前后各数一次物件，才能确知哪些是本脚本的。
    """
    record = gh.solve(doc, folder, dict(run, bake=False), gdoc, extracted, server, guids, versions)
    gh.require(not present(doc), "求解期间文档里出现了别的物件，已停止，没有删除任何物件")
    if record["geometry"] is not None and record["state"] is not None:
        try:
            objects = dict((gh.real(o).NickName, gh.real(o)) for o in gdoc.Objects)
            record["baked"] = gh.bake(doc, objects, "ARCHFLOW_" + run["run"])
        except Exception as e:
            traceback.print_exc()
            record["state"] = None
            record["messages"].append(["Exception", "", type(e).__name__])
    return record, present(doc)


def capture(doc, view, folder, run, baked, batch, gh, cam):
    """保存当前模型并截图。此时文档里应当只有这一版的物件。不改相机。"""
    import Rhino
    import System.Drawing
    viewport = view.ActiveViewport
    size = viewport.Size
    image, model = (os.path.join(folder, name.format(run)) for name in OUTPUTS)
    gh.require(not os.path.exists(image) and not os.path.exists(model), "图片或模型文件已存在")
    count = len(present(doc))
    gh.require(doc.Write3dmFile(model, Rhino.FileIO.FileWriteOptions()), "模型没有保存成功")
    view.Redraw()
    Rhino.RhinoApp.Wait()  # 让视口先画完。独立启动时曾出现线框外观
    points = corners(baked["mass"])
    shown = [viewport.WorldToClient(cam.point(p)) for _, p in points]
    gh.require(all(0 <= p.X <= size.Width and 0 <= p.Y <= size.Height for p in shown), "有定位点落在图外")
    shot = Rhino.Display.ViewCapture()
    shot.Width, shot.Height = size.Width, size.Height  # 与视口同尺寸，避免视锥改变
    shot.DrawAxes = shot.DrawGrid = shot.DrawGridAxes = shot.TransparentBackground = False
    bitmap = shot.CaptureToBitmap(view)
    gh.require(bitmap is not None, "截图失败")
    bitmap.Save(image, System.Drawing.Imaging.ImageFormat.Png)
    # 截图之后再读相机，记录的是出图时的实际值
    description = cam.describe(doc, viewport, VIEW + "-" + run, "perspective", "perspective", batch, gh.digest(model))
    description["exporter"] = TOOL
    return {"error": None, "image_sha256": gh.digest(image), "model_sha256": description["source_model_sha256"], "objects": count,
            "description": description, "host_points": [[p.X, p.Y] for p in shown], "captured_at": gh.now()}


def clear(doc, owned, gh):
    """只删 owned 中的物件。文档里多了或少了别的物件时，一个都不删，直接停止。"""
    import System
    gh.require(present(doc) == owned, "文档中的物件与本脚本烘焙的不一致，已停止，没有删除任何物件")
    for i in sorted(owned):
        doc.Objects.Delete(System.Guid(i), True)
    gh.require(not present(doc), "上一版的物件没有删干净")


def run(folder):
    import clr
    import Rhino
    gh, gh_sha256 = sibling("R06b", "gh_host")
    cam, cam_sha256 = sibling("R04a", "export_rhino")
    gh.require(sorted(os.listdir(folder)) == [DEFINITION, "request.json"], "文件夹中应当只有 request.json 和 definition.ghx")
    with open(os.path.join(folder, "request.json"), "rb") as f:
        request = json.loads(f.read().decode("utf-8"))
    check_request(request)
    gh.require(gh.digest(os.path.join(folder, DEFINITION)) == request["definition_sha256"], "定义与请求中的摘要不符")
    doc = Rhino.RhinoDoc.ActiveDoc
    gh.require(doc is not None and not present(doc), "请在空白的新文档中运行，以免改动已有模型")
    plugin = Rhino.RhinoApp.GetPlugInObject("Grasshopper")
    gh.require(plugin is not None, "Grasshopper 没有载入")
    plugin.LoadEditor()
    for name in ("Grasshopper", "GH_IO"):
        clr.AddReference(name)
    import Grasshopper
    server = Grasshopper.Instances.ComponentServer
    gh.require(server is not None, "Grasshopper 组件库没有就绪")

    view = doc.Views.ActiveView
    viewport = view.ActiveViewport
    gh.require(viewport.Size.Width > viewport.Size.Height, "请把视口调成横向")
    mode = Rhino.Display.DisplayModeDescription.FindByName("Shaded")
    gh.require(mode is not None, "找不到 Shaded 显示模式")
    viewport.DisplayMode = mode
    cam.aim(viewport, "perspective")  # 全程只设这一次

    versions = {"rhino_version": str(Rhino.RhinoApp.Version), "grasshopper_version": str(Grasshopper.Versioning.Version)}
    started = gh.now()
    batch = "GP-" + started.replace("-", "").replace(":", "")
    result = {"format": "archflow-pair-readback/1", "request_sha256": gh.digest(os.path.join(folder, "request.json")),
              "script_sha256": gh_sha256, "scripts": {"R06b/gh_host.py": gh_sha256, "R04a/export_rhino.py": cam_sha256,
                                                      "R06c/export_pair.py": gh.digest(os.path.abspath(__file__))},
              "build_problems": [], "export_batch": batch, "runs": [], "views": {}}
    result.update(versions)
    # 同一份定义只载入一次，依次改参，才能发现上一次的残留
    gdoc, extracted = gh.load(os.path.join(folder, DEFINITION))
    try:
        for r in request["runs"]:
            record, owned = solve(doc, folder, r, gdoc, extracted, server, request["component_guids"], versions, gh)
            result["runs"].append(record)
            try:
                gh.require(record["baked"] is not None and record["baked"]["mass"] is not None, "没有可以出图的体块")
                result["views"][r["run"]] = capture(doc, view, folder, r["run"], record["baked"], batch, gh, cam)
            except Exception as e:
                traceback.print_exc()
                result["views"][r["run"]] = {"error": type(e).__name__}
            clear(doc, owned, gh)
    finally:
        gdoc.Dispose()

    def write(name, data):
        with open(os.path.join(folder, name), "xb") as f:  # 已有同名文件时报错，不覆盖
            f.write(json.dumps(data, indent=1, sort_keys=True).encode("ascii"))

    write("readback.json", result)
    labels = [label for label, _ in corners([0] * 6)]
    write("measured.json", dict((r["run"], dict((label, None) for label in labels)) for r in request["runs"]))
    files = sorted(n for n in os.listdir(folder) if n != "measured.json")
    write("registration.json", {"format": "archflow-pair-registration/1", "export_batch": batch, "registered_at": gh.now(),
                                "files": dict((n, gh.digest(os.path.join(folder, n))) for n in files)})
    taken = sum(1 for v in result["views"].values() if v["error"] is None)
    print("已出图 %d 张，批次 %s。请立即把 registration.json 复制到独立台账" % (taken, batch))


if __name__ == "__main__":
    target = os.environ.get("ARCHFLOW_PAIR_DIR")
    if not target:
        import rhinoscriptsyntax
        target = rhinoscriptsyntax.BrowseForFolder(message="选择含 request.json 和 definition.ghx 的文件夹")
    if target:
        run(target)

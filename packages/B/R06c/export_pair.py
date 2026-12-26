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


def sibling(package, name):
    """按路径载入同一检出中的脚本，不经过 sys.modules，免得编辑器里留着旧版本。"""
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), package, name + ".py")
    spec = importlib.util.spec_from_file_location("archflow_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with open(path, "rb") as f:
        return module, hashlib.sha256(f.read()).hexdigest()


def corners(mass):
    """体块上四个角的标签和坐标，都在这个相机的轮廓上。前两个在地面，只改层高时不动。"""
    x0, y0, z0, x1, y1, z1 = mass
    return [("西南地面角", (x0, y0, z0)), ("东南地面角", (x1, y0, z0)), ("东南屋顶角", (x1, y0, z1)), ("西北屋顶角", (x0, y1, z1))]


def capture(doc, view, folder, run, baked, batch, gh, cam):
    """保存当前模型并截图。此时文档里应当只有这一版的物件。不改相机。"""
    import Rhino
    import System.Drawing
    viewport = view.ActiveViewport
    size = viewport.Size
    image, model = (os.path.join(folder, name.format(run)) for name in OUTPUTS)
    count = len(list(doc.Objects))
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


def clear(doc, gh):
    """删掉本脚本烘焙的物件。开始时已确认文档为空，所以不会删到别人的东西。"""
    for i in [o.Id for o in doc.Objects]:
        doc.Objects.Delete(i, True)
    gh.require(not list(doc.Objects), "上一版的物件没有删干净")


def run(folder):
    import clr
    import Rhino
    gh, gh_sha256 = sibling("R06b", "gh_host")
    cam, cam_sha256 = sibling("R04a", "export_rhino")
    gh.require(sorted(os.listdir(folder)) == ["definition.ghx", "request.json"], "文件夹中应当只有 request.json 和 definition.ghx")
    with open(os.path.join(folder, "request.json"), "rb") as f:
        request = json.loads(f.read().decode("utf-8"))
    doc = Rhino.RhinoDoc.ActiveDoc
    gh.require(doc is not None and not list(doc.Objects), "请在空白的新文档中运行，以免改动已有模型")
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
    gdoc, extracted = gh.load(os.path.join(folder, "definition.ghx"))
    try:
        for r in request["runs"]:
            record = gh.solve(doc, folder, r, gdoc, extracted, server, request["component_guids"], versions)
            result["runs"].append(record)
            try:
                gh.require(record["baked"] is not None and record["baked"]["mass"] is not None, "没有可以出图的体块")
                result["views"][r["run"]] = capture(doc, view, folder, r["run"], record["baked"], batch, gh, cam)
            except Exception as e:
                traceback.print_exc()
                result["views"][r["run"]] = {"error": type(e).__name__}
            clear(doc, gh)
    finally:
        gdoc.Dispose()

    def write(name, data):
        with open(os.path.join(folder, name), "wb") as f:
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

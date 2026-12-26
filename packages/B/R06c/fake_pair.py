"""在 R06b 的替身上补一个视口，只供自测。

相机沿用 R04a 自测里另写的矩阵投影，不调用被测代码。画面由当时文档里的体块画出，所以残留或漏改会反映在图上。
不能证明脚本在真实宿主中可用。
"""
from pathlib import Path
import sys
from types import SimpleNamespace as NS

from PIL import Image, ImageDraw

from packages.B.R04a.test_export_rhino import Viewport, vec
from packages.B.R06b import fake_gh

SKY = (157, 163, 170)
FACES = [((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)), ((0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))]
COLOURS = [(225, 225, 225), (200, 200, 200), (245, 245, 245)]


class Objects:
    """删除后编号不回收。"""

    def __init__(self, doc, stuck):
        self.doc, self.gone, self.stuck = doc, set(), stuck
        self.Count = 0

    def __iter__(self):
        """默认遍历略过隐藏物件，用字符串表示。"""
        return self.GetObjectList(NS(HiddenObjects=False))

    def GetObjectList(self, settings):
        return (NS(Id=i, Geometry=g) for i, g in enumerate(self.doc.shapes) if i not in self.gone and (settings.HiddenObjects or g != "隐藏"))

    def FindId(self, i):
        return NS(Geometry=self.doc.shapes[i])

    def Delete(self, i, quiet):
        if not self.stuck:
            self.gone.add(i)
        return not self.stuck


def install(monkeypatch, size=(1410, 744), objects=(), wireframe=False, stuck=False, before_shot=lambda n, viewport, doc: None, **host):
    """before_shot(第几张, 视口, 文档) 在每次截图前执行，用来制造宿主侧的错误。其余参数交给 fake_gh。"""
    doc = fake_gh.install(monkeypatch, **host)
    rhino = sys.modules["Rhino"]
    viewport, shots = Viewport(size), []
    doc.shapes += objects
    doc.Objects = Objects(doc, stuck)

    class Info:
        def __init__(self, v):
            import math
            self.FrustumTop, self.FrustumNear, self.FrustumBottom = v.half_height, v.near, -v.half_height
            self.FrustumRight = v.half_height * v.Size.Width / v.Size.Height
            self.FrustumLeft, self.CameraAngle = -self.FrustumRight, math.atan(v.half_height / v.near)

    class Capture:
        def CaptureToBitmap(self, view):
            before_shot(len(shots), viewport, doc)
            shots.append(viewport)
            im = Image.new("RGB", (self.Width, self.Height), SKY)
            pen = ImageDraw.Draw(im)
            for o in doc.Objects:
                if not isinstance(o.Geometry, fake_gh.Brep):
                    continue
                a, b = o.Geometry.points

                def at(unit):
                    p = viewport.WorldToClient(vec([a[i] + unit[i] * (b[i] - a[i]) for i in range(3)]))
                    return p.X, p.Y

                for face, colour in zip(FACES, COLOURS):
                    pen.polygon([at(u) for u in face], fill=None if wireframe else colour, outline="black")
                for u in ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 1, 1)):  # 四个定位角各画一个圆点，便于自测自动量点
                    x, y = at(u)
                    pen.ellipse((round(x) - 6, round(y) - 6, round(x) + 6, round(y) + 6), fill="black")
            return NS(Save=lambda path, kind: im.save(path, "PNG"))

    def save(path, options):
        Path(path).write_bytes(repr([getattr(o.Geometry, "points", None) for o in doc.Objects]).encode())
        return True

    doc.Views, doc.Write3dmFile = NS(ActiveView=NS(ActiveViewport=viewport, Redraw=lambda: None)), save
    rhino.RhinoApp.Wait = lambda: None
    rhino.Geometry = NS(Point3d=lambda *p: vec(p), Vector3d=lambda *p: vec(p))
    rhino.DocObjects.ObjectEnumeratorSettings = NS
    rhino.FileIO, rhino.DocObjects.ViewportInfo = NS(FileWriteOptions=lambda: None), Info
    rhino.Display = NS(ViewCapture=Capture, DisplayModeDescription=NS(FindByName=lambda n: n))
    drawing = sys.modules["System.Drawing"]
    drawing.Imaging = NS(ImageFormat=NS(Png="png"))
    return doc

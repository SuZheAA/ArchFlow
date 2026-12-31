"""Rhino 与 Grasshopper 的手写替身，只供自测。

按官方文档的签名手写，各组件的算法也是手写的，不能证明脚本在真实宿主中可用。
按接口返回的对象包一层 Iface，只露出 __implementation__，用来模拟 pythonnet 3 的行为。
"""
from itertools import accumulate
import re
import sys
from types import ModuleType, SimpleNamespace as NS
import uuid

NAMES = [("Number", "Params"), ("Integer", "Params"), ("Curve", "Params"), ("Brep", "Params"), ("Mass Addition", "Maths"),
         ("Addition", "Maths"), ("Multiplication", "Maths"), ("Merge", "Sets"), ("Series", "Sets"), ("Construct Point", "Vector"),
         ("XY Plane", "Vector"), ("Line", "Curve"), ("Rectangle", "Curve"), ("Box 2Pt", "Surface")]
PORTS = {"Mass Addition": (1, 2), "Merge": (2, 1), "Series": (3, 1), "Construct Point": (3, 1), "XY Plane": (1, 1), "Line": (2, 1),
         "Rectangle": (4, 2), "Box 2Pt": (3, 1), "Addition": (2, 1), "Multiplication": (2, 1)}


def guid(name, tab):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, tab + "/" + name))


def enum(text):
    return NS(ToString=lambda: text)


def point(p):
    return NS(X=float(p[0]), Y=float(p[1]), Z=float(p[2]))


class Iface:
    def __init__(self, x):
        self.__dict__["__implementation__"] = x


class Curve:
    def __init__(self, *points):
        self.points, self.PointAtStart, self.PointAtEnd = points, point(points[0]), point(points[-1])
        self.IsClosed = points[0] == points[-1]

    def IsLinear(self, tolerance):
        return len(self.points) == 2 and not self.IsClosed

    def GetLength(self):
        return sum(sum((a - b) ** 2 for a, b in zip(p, q)) ** 0.5 for p, q in zip(self.points, self.points[1:]))

    def GetBoundingBox(self, accurate):
        return NS(Min=point(list(map(min, zip(*self.points)))), Max=point(list(map(max, zip(*self.points)))))


class Brep(Curve):
    IsSolid = True

    def GetVolume(self):
        a, b = self.points
        return (b[0] - a[0]) * (b[1] - a[1]) * (b[2] - a[2])


class Tree:
    def __init__(self):
        self.data = []

    def Clear(self):
        self.data = []

    def Append(self, goo):
        self.data.append(goo.value)

    def AllData(self, skip_nulls):
        return [None if v is None else Iface(NS(ScriptVariable=lambda v=v: v)) for v in self.data if v is not None or not skip_nulls]


class Param:
    def __init__(self, name, tab="Params"):
        self.Name, self.ComponentGuid, self.sources = name, guid(name, tab), []
        self.PersistentData, self.volatile, self.messages, self.NickName = Tree(), Tree(), [], name

    @property
    def VolatileData(self):
        return Iface(self.volatile)

    def CreateAttributes(self):
        self.Attributes = NS()

    def AddSource(self, source):
        self.sources.append(source)

    def ExpireSolution(self, recompute):
        pass

    def RuntimeMessages(self, level):
        return [text for kind, text in self.messages if kind == level]

    def collect(self):
        self.volatile.data = [v for s in self.sources for v in s.volatile.data] if self.sources else list(self.PersistentData.data)

    def solve(self):
        self.collect()

    def BakeGeometry(self, doc, attributes, ids):
        for shape in self.volatile.data:
            doc.shapes.append(shape)
            ids.append(len(doc.shapes) - 1)


class Component(Param):
    def __init__(self, name, tab):
        super().__init__(name, tab)
        n, m = PORTS[name]
        self.inputs, self.outputs = [Param(f"I{i}") for i in range(n)], [Param(f"O{i}") for i in range(m)]
        self.Params = NS(Input=list(map(Iface, self.inputs)), Output=list(map(Iface, self.outputs)))

    def solve(self):
        for p in self.inputs:
            p.collect()
        given = [p.volatile.data for p in self.inputs]
        for p, values in zip(self.outputs, evaluate(self.Name, given)):
            p.volatile.data = values


def longest(*lists):
    """GH 的最长列表匹配：短的重复末项。"""
    n = max(map(len, lists)) if all(lists) else 0
    return [[v[min(i, len(v) - 1)] for v in lists] for i in range(n)]


def evaluate(name, given):
    if name == "Mass Addition":
        return [[sum(given[0])], list(accumulate(given[0]))]
    if name == "Merge":
        return [given[0] + given[1]]
    if name == "Series":
        return [[start + i * step for start, step, count in longest(*given) for i in range(int(count))]]
    if name == "Rectangle":
        shapes = [Curve((x, y, z), (x + w, y, z), (x + w, y + d, z), (x, y + d, z), (x, y, z)) for (x, y, z), w, d in longest(*given[:3])]
        return [shapes, [s.GetLength() for s in shapes]]
    each = {"Addition": lambda a, b: a + b, "Multiplication": lambda a, b: a * b, "Construct Point": lambda *p: p,
            "XY Plane": lambda p: p, "Line": Curve, "Box 2Pt": Brep}[name]
    return [[each(*row) for row in longest(*given[:2 if name == "Box 2Pt" else None])]]


def install(monkeypatch, absent=(), duplicated=(), unit="Millimeters", objects=0, locked=False, tweak=lambda gdoc: None):
    """tweak 在每次求解之后、读回之前执行，用来制造宿主侧的错误。"""
    known = [n for n in NAMES if n[0] not in absent]

    def create(name, tab):
        return Param(name) if tab == "Params" else Component(name, tab)

    def proxy(name, tab, obsolete=False):
        return NS(Obsolete=obsolete, Kind=enum("CompiledObject"), Exposure=enum("primary"), Guid=guid(name, tab),
                  Desc=Iface(NS(Category=tab, Name=name)), CreateInstance=lambda: Iface(create(name, tab)))

    proxies = [proxy(*n) for n in known] + [proxy(n, t) for n, t in NAMES if n in duplicated]
    proxies += [proxy("Merge", "Sets", True), proxy("Line", "Params"), proxy("Rectangle", "Params")]  # 旧版与同名参数，应被忽略
    server = NS(ObjectProxies=list(map(Iface, proxies)),
                EmitObjectProxy=lambda g: next((Iface(p) for p in proxies if p.Guid == g), None))

    class GH_Document:
        EnableSolutions = not locked
        SolutionState = enum("PreProcess")

        def __init__(self):
            self.objects = []

        Objects = property(lambda self: list(map(Iface, self.objects)))
        ObjectCount = property(lambda self: len(self.objects))

        def AddObject(self, obj, update, index):
            self.objects.insert(index, obj)
            return True

        def NewSolution(self, expire_all, mode):
            for o in self.objects:
                o.solve()
            self.SolutionState = enum("PostProcess")
            tweak(self)

        def Dispose(self):
            pass

    class GH_Archive:
        """真实格式另有结构，这里只保留每个对象的编号、昵称、来源和持久数据。"""

        def AppendObject(self, gdoc, name):
            owner = {id(p): f"{o.NickName}:{i}" for o in gdoc.objects for i, p in enumerate(getattr(o, "outputs", [o]))}
            rows = []
            for o in gdoc.objects:
                wires = [[owner[id(s)] for s in p.sources] for p in getattr(o, "inputs", [o])]
                rows.append(f"<object guid='{o.ComponentGuid}' nick='{o.NickName}' wires=\"{wires}\" data='{o.PersistentData.data}'/>")
            self.text = "\n".join(rows)
            return True

        def Serialize_Xml(self):
            return self.text

        def Deserialize_Xml(self, text):
            self.text = text
            return True

        def ExtractObject(self, gdoc, name):
            made, complete = {}, True
            for g, nick, wires, data in re.findall(r"guid='(.*?)' nick='(.*?)' wires=\"(.*?)\" data='(.*?)'", self.text):
                match = next((n for n in known if guid(*n) == g), None)
                if match is None:  # 占位符：保留昵称和编号，没有输出
                    obj, complete = Param("占位"), False
                    obj.ComponentGuid, obj.outputs = g, [Param("O0")]
                else:
                    obj = create(*match)
                    for p, sources in zip(getattr(obj, "inputs", [obj]), eval(wires)):
                        for s in sources:
                            source, index = s.split(":")
                            p.AddSource(getattr(made[source], "outputs", [made[source]])[int(index)])
                obj.NickName, obj.PersistentData.data = nick, eval(data)
                made[nick] = obj
                gdoc.objects.append(obj)
            return complete

    doc = NS(shapes=[], layers=[], ModelUnitSystem=enum(unit))
    doc.Objects = NS(Count=objects, FindId=lambda i: NS(Geometry=doc.shapes[i]))
    doc.Layers = NS(Add=lambda layer: doc.layers.append(layer.Name) or len(doc.layers) - 1)
    modules = {n: ModuleType(n) for n in ("clr", "Rhino", "System", "System.Drawing", "System.Collections", "System.Collections.Generic",
                                          "Grasshopper", "Grasshopper.Kernel", "Grasshopper.Kernel.Types", "GH_IO", "GH_IO.Serialization")}
    for name, module in modules.items():
        parent, _, child = name.rpartition(".")
        if parent:
            setattr(modules[parent], child, module)
        monkeypatch.setitem(sys.modules, name, module)
    modules["clr"].AddReference = lambda name: None
    modules["Rhino"].RhinoDoc = NS(ActiveDoc=doc)
    modules["Rhino"].RhinoApp = NS(Version="替身-9", GetPlugInObject=lambda name: NS(LoadEditor=lambda: None))
    modules["Rhino"].DocObjects = NS(Layer=NS, ObjectAttributes=NS)
    modules["System"].Guid = int
    modules["System.Drawing"].PointF = lambda x, y: (x, y)
    modules["System.Collections.Generic"].List = {int: list}
    modules["Grasshopper"].Instances = NS(ComponentServer=server)
    modules["Grasshopper"].Versioning = NS(Version="替身-1")
    kernel = modules["Grasshopper.Kernel"]
    kernel.GH_Document, kernel.GH_SolutionMode = GH_Document, NS(Silent=2)
    kernel.GH_RuntimeMessageLevel = NS(Error="Error", Warning="Warning")
    modules["Grasshopper.Kernel.Types"].GH_Number = lambda v: NS(value=float(v))
    modules["Grasshopper.Kernel.Types"].GH_Integer = lambda v: NS(value=int(v))
    modules["GH_IO.Serialization"].GH_Archive = GH_Archive
    return doc

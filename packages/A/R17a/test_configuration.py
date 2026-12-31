from io import BytesIO
import json
from pathlib import Path

from PIL import Image
import pytest

from packages.A.R02b.compiler import InvalidBrief
from packages.A.R16b.projects import Projects, ProjectError
from packages.A.R16c.archive import Archive, MIGRATIONS as FILES
from packages.A.R16e.jobs import MIGRATIONS as RUNS
from packages.A.R16f.adapters import LINE, BLOCK, profile
from packages.A.R16g.templates import Templates, MIGRATIONS
from packages.A.R16g.test_templates import FIELDS
from packages.A.R17a.configuration import Configurations


@pytest.fixture
def sample(tmp_path):
    db = Projects(tmp_path)
    db.migrate(extensions=[FILES, RUNS, MIGRATIONS])
    ws = db.for_owner("local")
    pid = ws.create("住宅")["project_id"]
    book = Templates(ws, [profile(LINE), profile(BLOCK)])
    bid = book.save(pid, FIELDS)["brief"]["design_brief_id"]
    archive = Archive(ws)
    buf = BytesIO()
    Image.new("RGB", (1600, 1200)).save(buf, "PNG")
    original = archive.add(pid, buf.getvalue(), "test.png", "自制", "local")
    example = Path(__file__).resolve().parents[3] / "contracts/v1/examples/valid.json"
    view = next(r for r in json.loads(example.read_text("utf8"))["records"]
                if r["contract"] == "source_view")
    view.update(project_id=pid, asset_id=original["asset_id"], variant_id=None)
    buf = BytesIO()
    Image.new("RGB", (512, 512)).save(buf, "PNG")
    norm = archive.add(pid, buf.getvalue(), "small.png", "测试衍生夹具", "local")
    norm.update(role="normalized", origin=dict(type="derived", parent_asset_id=original["asset_id"],
                tool=dict(name="fixture", version="1"), params_sha256="a" * 64))
    with db.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=?",
                             (json.dumps(norm), norm["asset_id"]))
    view["normalization"]["asset_id"] = norm["asset_id"]
    view["verification"]["registered_sha256"] = original["sha256"]
    return Configurations(archive, book, lambda p, v: view), pid, bid, view


def test_load_only_needs_read_access(sample, monkeypatch):
    c, pid, bid, _ = sample
    key = c.save(pid, bid, 1, LINE, {"seed": 0})
    ws = c.archive.ws

    def deny_write(*args):
        raise ProjectError("READ_ONLY")

    monkeypatch.setattr(ws, "scope", deny_write)
    assert c.load(pid, key)["request"]["brief"]["version"] == 1
    with pytest.raises(ProjectError, match="READ_ONLY"):
        c.save(pid, bid, 1, LINE, {"seed": 42})
    ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
    with pytest.raises(ProjectError, match="PROJECT_ARCHIVED"):
        c.load(pid, key)
    assert not c.history(pid, key)["executable"]


def test_replay(sample):
    c, p, b, v = sample
    key = c.save(p, b, 1, LINE, {"seed": 13})
    assert key == c.save(p, b, 1, LINE, {"seed": 13})
    c.templates.save(p, dict(FIELDS, style="素描"), b, 1)
    req = c.load(p, key)["request"]
    assert "写实" in req["prompt"]["positive"]
    assert [s["source"] for s in req["settings"]] == ["default", "explicit"]
    with pytest.raises(InvalidBrief):
        c.save(p, b, 1, BLOCK, {"seed": 13})
    with pytest.raises(InvalidBrief):
        c.save(p, b, 1, LINE, {"width": 1})
    with pytest.raises(ProjectError, match="REF_MISSING"):
        c.load(c.archive.ws.create("其他")["project_id"], key)
    (c.archive.ws.scope(p, "tasks") / (key + ".json")).write_bytes(b"{}")
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        c.load(p, key)


@pytest.mark.parametrize("host", ["rhino", "sketchup"])
def test_reference(sample, host):
    c, p, b, v = sample
    v["host"]["kind"] = host
    key = c.save(p, b, 1, LINE, {}, v["source_view_id"])
    item = c.load(p, key)
    assert not item["reference"]["executable"] and item["request"]["input_asset_id"] is None
    c.archive.revoke(p, v["asset_id"])
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        c.load(p, key)


@pytest.mark.parametrize("issue", ["camera", "projection", "digest", "project", "missing", "anchor", "offset"])
def test_reject(sample, issue):
    c, p, b, v = sample
    if issue == "camera":
        v["camera"]["position"] = v["camera"]["target"]
    if issue == "projection":
        v["projection"] = "orthographic"
    if issue == "digest":
        v["verification"]["registered_sha256"] = "f" * 64
    if issue == "project":
        v["project_id"] = "prj_other0001"
    if issue == "anchor":
        v["anchors"][0]["normalized"][0] += 10
    if issue == "offset":
        v["normalization"]["offset"]["y"] = 200
    if issue == "missing":
        c.registry = None
    with pytest.raises((InvalidBrief, ProjectError)):
        c.save(p, b, 1, LINE, {}, v["source_view_id"])


@pytest.mark.parametrize("issue,expected", [
    ("pending", "APPROVAL_MISSING"), ("host", "HOST_MISSING"), ("project", "PROJECT_MISMATCH"),
    ("role", "TRANSFORM_INVALID"), ("parent", "TRANSFORM_INVALID"), ("exif", "TRANSFORM_INVALID"),
    ("aspect", "TRANSFORM_INVALID"), ("points", "TRANSFORM_INVALID")
])
def test_independent_guards(sample, issue, expected):
    c, p, b, view = sample
    if issue == "pending":
        view["verification"].update(status="pending", reason="待核验")
    elif issue == "host":
        view["host"]["kind"] = "other"
    elif issue == "project":
        view["project_id"] = "prj_other0001"
    elif issue == "aspect":
        # 仅改变纵向缩放，定位点仍精确匹配，目标边界仍合法。
        norm = view["normalization"]
        norm["scaled_size"]["height"] = 300
        for a in view["anchors"]:
            a["normalized"][1] = a["source"][1] * 300 / 1200 + norm["offset"]["y"]
    elif issue == "points":
        view["anchors"][3] = dict(view["anchors"][2], label="重复点")
    elif issue == "exif":
        # 文件和登记同时包含旋转标记，先通过归档核对，再由归一图规则拒绝。
        raw, exif = BytesIO(), Image.Exif()
        exif[274] = 6
        Image.new("RGB", (512, 512)).save(raw, "PNG", exif=exif)
        rotated = c.archive.add(p, raw.getvalue(), "rotated.png", "自制", "local")
        assert rotated["exif_orientation"] == 6
        with c.archive.ws.store.engine.begin() as db:
            source = c.archive._get(db, p, view["normalization"]["asset_id"])
            rotated.update(role="normalized", origin=source["origin"])
            view["normalization"]["asset_id"] = rotated["asset_id"]
            db.exec_driver_sql("UPDATE assets SET record=? WHERE project_id=? AND asset_id=?",
                               (json.dumps(rotated), p, rotated["asset_id"]))
    else:
        aid = view["normalization"]["asset_id"]
        with c.archive.ws.store.engine.begin() as db:
            raw = db.exec_driver_sql("SELECT record FROM assets WHERE asset_id=?", (aid,)).scalar()
            row = json.loads(raw)
            if issue == "role":
                row["role"] = "thumbnail"
            elif issue == "parent":
                row["origin"]["parent_asset_id"] = "ast_other0001"
            db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=?", (json.dumps(row), aid))
    with pytest.raises(ProjectError, match=expected):
        c.save(p, b, 1, LINE, {}, view["source_view_id"])


def test_recheck_registry(sample):
    c, p, b, view = sample
    key = c.save(p, b, 1, LINE, {}, view["source_view_id"])
    view["camera"]["vertical_fov_deg"] = 50
    with pytest.raises(ProjectError, match="VERSION_STALE"):
        c.load(p, key)
    view["verification"].update(status="pending", reason="复核")
    with pytest.raises(ProjectError, match="APPROVAL_MISSING"):
        c.load(p, key)


def test_history_does_not_enable_reuse(sample, monkeypatch):
    from packages.A.R17a import configuration
    c, p, b, _ = sample
    key = c.save(p, b, 1, LINE, {})
    snapshot = c.history(p, key)
    assert not snapshot["executable"] and "reference" not in snapshot
    monkeypatch.setattr(configuration, "profile", lambda cid: profile(BLOCK))
    with pytest.raises(ProjectError, match="VERSION_STALE"):
        c.load(p, key)
    assert c.history(p, key) == snapshot
    ws = c.archive.ws
    ws.update(p, expected=ws.open(p)["updated_at"], archive=True)
    assert c.history(p, key) == snapshot
    with pytest.raises(ProjectError, match="PROJECT_ARCHIVED"):
        c.load(p, key)


def test_invalid_keys(sample):
    c, p, b, v = sample
    for version, opts in [(2**70, {}), (1, {"": 3}), (1, [])]:
        with pytest.raises(ProjectError, match="PARAMETER_INVALID"):
            c.save(p, b, version, LINE, opts)
    v["camera"]["position"][0] = float("nan")
    with pytest.raises((ProjectError, InvalidBrief)):
        c.save(p, b, 1, LINE, {}, v["source_view_id"])


def test_copied_history_rejected(sample):
    from shutil import copyfile

    c, pid, bid, _ = sample
    ws = c.archive.ws
    key = c.save(pid, bid, 1, LINE, {})
    other = ws.create("另一项目")["project_id"]
    name = key + ".json"
    copyfile(ws.scope(pid, "tasks") / name, ws.scope(other, "tasks") / name)
    with pytest.raises(ProjectError, match="PROJECT_MISMATCH"):
        c.history(other, key)


def test_rotated_original_matches_oriented_crop(sample):
    c, pid, bid, view = sample
    raw = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (1200, 1600), "black").save(raw, "PNG", exif=exif)
    image = c.archive.add(pid, raw.getvalue(), "rotate.png", "自制", "local")
    assert image["exif_orientation"] == 6
    view["asset_id"] = image["asset_id"]
    view["verification"]["registered_sha256"] = image["sha256"]
    norm = view["normalization"]
    assert norm["crop"]["width"] == 1600 and norm["crop"]["height"] == 1200
    with c.archive.ws.store.engine.begin() as db:
        record = db.exec_driver_sql("SELECT record FROM assets WHERE asset_id=?",
                                    (norm["asset_id"],)).scalar()
        derived = json.loads(record)
        derived["origin"]["parent_asset_id"] = image["asset_id"]
        db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=?",
                           (json.dumps(derived), norm["asset_id"]))
    key = c.save(pid, bid, 1, LINE, {}, view["source_view_id"])
    assert c.load(pid, key)["reference"]["orientation"] == 6
    assert c.history(pid, key)["executable"] is False
    assert c.archive.read(pid, image["asset_id"])[1] == raw.getvalue()


@pytest.mark.parametrize("asset", ["original", "normalized"])
@pytest.mark.parametrize("host", ["rhino", "sketchup"])
def test_build_rechecks_pair_after_last_file(sample, monkeypatch, asset, host):
    c, pid, bid, view = sample
    view["host"]["kind"] = host
    original = view["asset_id"]
    normalized = view["normalization"]["asset_id"]
    read = c.archive.read
    visited = []

    def withdraw(project, aid):
        result = read(project, aid)
        visited.append(aid)
        if aid == normalized:
            c.archive.revoke(pid, original if asset == "original" else normalized)
        return result

    monkeypatch.setattr(c.archive, "read", withdraw)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        c.build(pid, bid, 1, LINE, {}, view["source_view_id"])
    assert visited == [original, normalized]


@pytest.mark.parametrize("change,code", [
    ("archive", "PROJECT_ARCHIVED"), ("archive_no_view", "PROJECT_ARCHIVED"),
    ("original", "AUTH_DENIED"), ("normalized", "AUTH_DENIED"),
    ("expired", "AUTH_DENIED"), ("record", "VERSION_STALE"),
])
def test_load_rechecks_after_rebuild(sample, monkeypatch, change, code):
    c, pid, bid, view = sample
    key = c.save(pid, bid, 1, LINE, {}, None if change == "archive_no_view" else view["source_view_id"])
    ws = c.archive.ws
    before = c.history(pid, key)
    previous = c.build
    normalized = view["normalization"]["asset_id"]

    def change_after_read(*args):
        item = previous(*args)
        if change.startswith("archive"):
            ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
        elif change in ("original", "normalized"):
            c.archive.revoke(pid, view["asset_id"] if change == "original" else normalized)
        else:
            with ws.store.engine.begin() as db:
                row = c.archive._get(db, pid, normalized)
                if change == "expired":
                    row["rights"]["expires_at"] = "2020-01-01T00:00:00Z"
                else:
                    row["rights"]["authorization_ref"] = "不同的本机凭据编号"
                db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=? AND project_id=?",
                                   (json.dumps(row), normalized, pid))
        return item

    monkeypatch.setattr(c, "build", change_after_read)
    with pytest.raises(ProjectError, match=code):
        c.load(pid, key)
    assert c.history(pid, key) == before and not before["executable"]


def test_unrelated_write_does_not_invalidate_load(sample, monkeypatch):
    c, pid, bid, view = sample
    key = c.save(pid, bid, 1, LINE, {}, view["source_view_id"])
    saved = c.load(pid, key)
    build = c.build

    def unrelated(*args):
        item = build(*args)
        c.archive.ws.create("独立项目")
        return item

    monkeypatch.setattr(c, "build", unrelated)
    assert c.load(pid, key) == saved


@pytest.mark.parametrize("detached", [False, True], ids=["live", "copy"])
@pytest.mark.parametrize("change", ["pending", "camera", "unchanged"])
def test_registry_during_last_read(sample, monkeypatch, detached, change):
    from copy import deepcopy

    c, pid, bid, view = sample
    vid = view["source_view_id"]
    current = [view]
    c.registry = lambda p, v: deepcopy(current[0]) if detached else current[0]
    original = c.archive.read
    normalized = view["normalization"]["asset_id"]

    def after_file(p, aid):
        result = original(p, aid)
        if aid == normalized:
            if change == "pending":
                current[0]["verification"].update(status="pending", reason="复核")
            elif change == "camera":
                current[0]["camera"]["vertical_fov_deg"] = 50
            else:
                current[0] = deepcopy(current[0])
        return result

    monkeypatch.setattr(c.archive, "read", after_file)
    if change == "unchanged":
        item = c.build(pid, bid, 1, LINE, {}, vid)
        assert item["reference"]["view"] == view
    else:
        with pytest.raises(ProjectError, match="VERSION_STALE"):
            c.build(pid, bid, 1, LINE, {}, vid)


@pytest.mark.parametrize("operation", ["load", "save"])
@pytest.mark.parametrize("missing", [False, True], ids=["updated", "missing"])
def test_registry_after_rebuild(sample, monkeypatch, operation, missing):
    from copy import deepcopy

    c, pid, bid, view = sample
    vid = view["source_view_id"]
    key = c.save(pid, bid, 1, LINE, {}, vid)
    old = c.history(pid, key)
    current = [view]
    c.registry = lambda p, v: deepcopy(current[0])
    original = c.build
    folder = c.archive.ws.scope(pid, "tasks")
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    count = 0

    def after_rebuild(*args, **kwargs):
        nonlocal count
        item = original(*args, **kwargs)
        count += 1
        if count == (1 if operation == "load" else 2):
            if missing:
                current[0] = None
            else:
                current[0]["camera"]["vertical_fov_deg"] = 50
        return item

    monkeypatch.setattr(c, "build", after_rebuild)
    with pytest.raises(ProjectError, match="REF_MISSING" if missing else "VERSION_STALE"):
        if operation == "load":
            c.load(pid, key)
        else:
            c.save(pid, bid, 1, LINE, {"seed": 33}, vid)
    assert before == {p.name: p.read_bytes() for p in folder.iterdir()}
    assert c.history(pid, key) == old and not old["executable"]


@pytest.mark.parametrize("fault", [
    "duplicate", "nested", "spacing", "broken", "empty", "mode", "schema",
    "brief", "settings", "adapter", "reference", "template", "control",
])
def test_stored_snapshot_boundary(sample, fault):
    from hashlib import sha256
    import rfc8785

    c, pid, bid, view = sample
    key = c.save(pid, bid, 1, LINE, {"seed": 13}, view["source_view_id"])
    ws = c.archive.ws
    folder = ws.scope(pid, "tasks")
    raw = (folder / (key + ".json")).read_bytes()
    snapshot = c.history(pid, key)
    item = json.loads(raw)
    edits = {
        "mode": (item, "mode", "real"),
        "schema": (item, "schema_version", True),
        "brief": (item["request"], "brief", None),
        "settings": (item["request"], "settings", [None]),
        "adapter": (item["capability"], "adapter", None),
        "reference": (item["reference"], "view", {}),
        "template": (item, "template_sha256", "bad"),
    }
    if fault in edits:
        obj, name, value = edits[fault]
        obj[name] = value
        data = rfc8785.dumps(item)
    else:
        data = {
            "duplicate": b'{"project_id":"other",' + raw[1:],
            "nested": raw.replace(b'"settings":', b'"settings":null,"settings":', 1),
            "spacing": raw + b"\n", "broken": raw[:-1], "empty": b"{}", "control": raw,
        }[fault]
    other = sha256(data).hexdigest()
    if fault == "control":
        assert other == key and c.load(pid, key) == item
    else:
        # 新的文件按自身字节命名，原配置保持不变。
        assert other != key
        path = folder / (other + ".json")
        with path.open("xb") as f:
            f.write(data)
        for check in (c.history, c.load):
            with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
                check(pid, other)
    ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
    assert c.history(pid, key) == snapshot and not snapshot["executable"]
    if other != key:
        with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
            c.history(pid, other)
        assert path.read_bytes() == data
    assert (folder / (key + ".json")).read_bytes() == raw


@pytest.mark.parametrize("host", ["rhino", "sketchup"])
@pytest.mark.parametrize("case", [
    "left", "right", "pad_top", "pad_bottom", "coincident", "horizontal", "vertical",
    "corners", "inside_limit", "fractional",
])
def test_normalized_anchor_extent(sample, host, case):
    c, pid, brief, view = sample
    view["host"]["kind"] = host
    # 1600 × 1200 缩放到 512 × 384，上下各留 64。定位误差均不超过 1 像素。
    anchors = view["anchors"]

    def put(i, x, y, u, v):
        anchors[i].update(source=[x, y], normalized=[u, v])

    if case == "left":
        put(0, 0, 500, -0.5, 224)
    elif case == "right":
        put(0, 1600, 500, 512.5, 224)
    elif case == "pad_top":
        put(0, 400, 0, 128, 63.5)
    elif case == "pad_bottom":
        put(0, 400, 1200, 128, 448.5)
    elif case == "coincident":
        put(3, 801, 1100, 256, 416)
    elif case == "horizontal":
        for i in range(4):
            put(i, 200 * i, 500 + i, 64 * i, 224)
    elif case == "vertical":
        for i in range(4):
            put(i, 400 + i, 200 * i, 128, 64 + 64 * i)
    elif case == "corners":
        for i, (x, y) in enumerate([(0, 0), (1600, 0), (0, 1200), (1600, 1200)]):
            put(i, x, y, x * .32, y * .32 + 64)
    elif case == "inside_limit":
        put(0, 400, 500, 129, 223)
    else:
        put(0, 400.25, 500.25, 128.08, 224.08)

    args = pid, brief, 1, LINE, {}, view["source_view_id"]
    if case in {"corners", "inside_limit", "fractional"}:
        key = c.save(*args)
        assert c.load(pid, key)["reference"]["view"]["anchors"] == anchors
    else:
        folder = c.archive.ws.scope(pid, "tasks")
        before = set(folder.iterdir())
        with pytest.raises(ProjectError, match="TRANSFORM_INVALID"):
            c.save(*args)
        assert set(folder.iterdir()) == before


def test_changed_anchor_registration_blocks_load_not_history(sample):
    c, pid, brief, view = sample
    key = c.save(pid, brief, 1, LINE, {}, view["source_view_id"])
    history = c.history(pid, key)
    view["anchors"][0].update(source=[0, 500], normalized=[-0.5, 224])
    with pytest.raises(ProjectError, match="TRANSFORM_INVALID"):
        c.load(pid, key)
    assert c.history(pid, key) == history
    assert history["executable"] is False


@pytest.mark.parametrize("fault", [
    "size_missing", "size_small", "rotate", "zero_orientation", "boolean_orientation",
    "original_digest", "normalized_digest", "cross_project", "checked", "executable",
    "no_view", "without_orientation", "orientation_one", "control",
])
def test_saved_reference_history(sample, monkeypatch, fault):
    """只读恢复使用记录内的尺寸、方向和原图登记，不重新打开工程素材。"""
    from hashlib import sha256
    import rfc8785

    c, pid, bid, view = sample
    key = c.save(pid, bid, 1, LINE, {"seed": 13}, view["source_view_id"])
    folder = c.archive.ws.scope(pid, "tasks")
    original = folder / (key + ".json")
    raw = original.read_bytes()
    expected = c.history(pid, key)
    item = json.loads(raw)
    ref = item["reference"]
    assert ref["orientation"] is None
    if fault == "size_missing":
        del ref["original_size"]["height"]
    elif fault == "size_small":
        ref["original_size"]["width"] -= 1
    elif fault == "cross_project":
        ref["view"]["project_id"] = "prj_" + "a" * 24
    elif fault == "without_orientation":
        del ref["orientation"]
    elif fault == "no_view":
        del ref["view"]
    elif fault != "control":
        field, value = {
            "rotate": ("orientation", 6),
            "zero_orientation": ("orientation", 0),
            "boolean_orientation": ("orientation", True),
            "original_digest": ("original_sha256", "0" * 64),
            "normalized_digest": ("normalized_sha256", "missing"),
            "checked": ("normalization_checked", 1),
            "executable": ("executable", True),
            "orientation_one": ("orientation", 1),
        }[fault]
        ref[field] = value
    data = rfc8785.dumps(item)
    other = sha256(data).hexdigest()
    restored = folder / (other + ".json")
    if fault != "control":
        assert other != key
        with restored.open("xb") as f:
            f.write(data)
    ws = c.archive.ws
    ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])

    def unexpected(*args, **kwargs):
        pytest.fail("history must not open assets or read live registration")

    monkeypatch.setattr(c.archive, "read", unexpected)
    monkeypatch.setattr(c, "registry", unexpected)
    if fault in ("control", "orientation_one"):
        assert c.history(pid, other) == expected and not expected["executable"]
    else:
        with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
            c.history(pid, other)
    assert original.read_bytes() == raw and restored.read_bytes() == data
    assert c.history(pid, key) == expected


@pytest.mark.parametrize("host", ["rhino", "sketchup"])
@pytest.mark.parametrize("case", [
    "canvas", "scale", "source", "projection", "padding", "coincident", "horizontal",
    "corners", "limit", "fractional",
])
def test_stored_transform_is_self_consistent(sample, monkeypatch, host, case):
    from hashlib import sha256

    import rfc8785

    c, pid, bid, view = sample
    view["host"]["kind"] = host
    key = c.save(pid, bid, 1, LINE, {"seed": 13}, view["source_view_id"])
    ws = c.archive.ws
    folder = ws.scope(pid, "tasks")
    raw = (folder / (key + ".json")).read_bytes()
    snapshot = c.history(pid, key)
    item = json.loads(raw)
    stored = item["reference"]["view"]
    norm = stored["normalization"]

    def put(i, x, y, u, v):
        stored["anchors"][i].update(source=[x, y], normalized=[u, v])

    if case == "canvas":
        norm["target_size"]["height"] = 447
    elif case == "scale":
        norm["scaled_size"]["height"] = 386
        for anchor in stored["anchors"]:
            anchor["normalized"][1] = 64 + anchor["source"][1] * 386 / 1200
    elif case == "source":
        put(0, 1601, 500, 512, 224)
    elif case == "projection":
        put(0, 400, 500, 129.01, 224)
    elif case == "padding":
        put(0, 400, 0, 128, 63.5)
    elif case == "coincident":
        put(3, 801, 1100, 256, 416)
    elif case == "horizontal":
        for i in range(4):
            put(i, 200 * i, 500 + i, 64 * i, 224)
    elif case == "corners":
        for i, (x, y) in enumerate([(0, 0), (1600, 0), (0, 1200), (1600, 1200)]):
            put(i, x, y, x * .32, y * .32 + 64)
    elif case == "limit":
        put(0, 400, 500, 129, 223)
    else:
        put(0, 400.25, 500.25, 128.08, 224.08)

    # 每份副本都有匹配的规范字节与文件名，历史查询不得访问当前登记或素材。
    data = rfc8785.dumps(item)
    other = sha256(data).hexdigest()
    path = folder / (other + ".json")
    with path.open("xb") as f:
        f.write(data)

    def deny(*args, **kwargs):
        pytest.fail("unexpected live lookup")

    monkeypatch.setattr(c, "registry", deny)
    monkeypatch.setattr(c.archive, "read", deny)
    invalid = case not in {"corners", "limit", "fractional"}
    ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
    before = set(folder.iterdir())
    if invalid:
        with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
            c.history(pid, other)
    else:
        assert c.history(pid, other) == snapshot
    assert c.history(pid, key) == snapshot and not snapshot["executable"]
    assert set(folder.iterdir()) == before
    assert path.read_bytes() == data and (folder / (key + ".json")).read_bytes() == raw


@pytest.mark.parametrize("ref", [" ", "\t\r\n", "\u3000\u00a0", "\u200b", "\u3000\ufeff\u2060\t"])
def test_blank_registration_ref_stops_before_read(sample, monkeypatch, ref):
    c, pid, bid, view = sample
    key = c.save(pid, bid, 1, LINE, {}, view["source_view_id"])
    folder = c.archive.ws.scope(pid, "tasks")
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    view["verification"]["registration_ref"] = ref
    with monkeypatch.context() as patch:
        patch.setattr(c.archive, "read", lambda *args: pytest.fail("空白登记不应读取资产"))
        with pytest.raises(ProjectError, match="^APPROVAL_MISSING$"):
            c.save(pid, bid, 1, LINE, {"seed": 7}, view["source_view_id"])
    with pytest.raises(ProjectError, match="^APPROVAL_MISSING$"):
        c.load(pid, key)
    assert not c.history(pid, key)["executable"]
    assert before == {p.name: p.read_bytes() for p in folder.iterdir()}


@pytest.mark.parametrize("host", ["rhino", "sketchup"])
@pytest.mark.parametrize("case", ["blank", "format", "pending", "retained"])
def test_archived_registration_snapshot(sample, monkeypatch, host, case):
    from hashlib import sha256
    import rfc8785

    c, pid, bid, view = sample
    view["host"]["kind"] = host
    view["verification"]["registration_ref"] = "  批次 / 导图  "
    key = c.save(pid, bid, 1, LINE, {}, view["source_view_id"])
    ws = c.archive.ws
    folder = ws.scope(pid, "tasks")
    item = json.loads((folder / (key + ".json")).read_bytes())
    proof = item["reference"]["view"]["verification"]
    assert proof["registration_ref"] == "  批次 / 导图  "
    if case in ("blank", "format"):
        proof["registration_ref"] = "\u3000\t" if case == "blank" else "\u200b\u2060"
    elif case == "pending":
        proof.update(status="pending", reason="待核验")
    raw = rfc8785.dumps(item)
    other = sha256(raw).hexdigest()
    if case != "retained":
        with (folder / (other + ".json")).open("xb") as f:
            f.write(raw)
    ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
    monkeypatch.setattr(c, "registry", lambda *args: pytest.fail("不得重查登记"))
    monkeypatch.setattr(c.archive, "read", lambda *args: pytest.fail("不得读取素材"))
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    if case == "retained":
        assert other == key
    else:
        with pytest.raises(ProjectError, match="^STATE_INCONSISTENT$"):
            c.history(pid, other)
    assert not c.history(pid, key)["executable"]
    assert before == {p.name: p.read_bytes() for p in folder.iterdir()}


@pytest.mark.parametrize("host", ["rhino", "sketchup"])
@pytest.mark.parametrize("fault", [
    "missing", "view", "image", "host", "projection", "camera", "eye", "up", "parallel",
    "near_parallel", "large_parallel", "small_valid", "large_valid", "parallel_projection", "intact",
])
def test_stored_image_reference(sample, monkeypatch, host, fault):
    """构造图生图的已保存请求。结构检查不应依赖当前模板、登记或图像。"""
    from hashlib import sha256
    import rfc8785

    c, pid, bid, registered = sample
    registered["host"]["kind"] = host
    key = c.save(pid, bid, 1, LINE, {"seed": 42}, registered["source_view_id"])
    ws = c.archive.ws
    folder = ws.scope(pid, "tasks")
    raw = (folder / (key + ".json")).read_bytes()
    item = json.loads(raw)
    view = item["reference"]["view"]
    camera = view["camera"]
    item["capability"]["tasks"] = ["image_to_image"]
    item["request"].update(task="image_to_image", source_view_id=view["source_view_id"],
                           input_asset_id=view["normalization"]["asset_id"])
    if fault == "missing":
        item["reference"] = None
    elif fault == "view":
        view["source_view_id"] = "viw_other0001"
    elif fault == "image":
        view["normalization"]["asset_id"] = "ast_other0001"
    elif fault == "host":
        view["host"]["kind"] = "other"
    elif fault == "projection":
        view["projection"] = "unknown"
    elif fault == "camera":
        view["camera"] = None
    elif fault == "eye":
        camera["position"] = camera["target"]
    elif fault == "up":
        camera["up"] = [0, 0, 0]
    elif fault in ("parallel", "near_parallel", "large_parallel"):
        scale = 1e200 if fault == "large_parallel" else 1
        delta = 1e-10 if fault == "near_parallel" else 0
        camera.update(position=[0, 0, 0], target=[scale, scale, scale], up=[1, 1, 1 + delta])
        if fault == "large_parallel":
            camera["up"] = camera["target"]
    elif fault in ("small_valid", "large_valid"):
        scale = 1e-200 if fault == "small_valid" else 1e200
        camera.update(position=[0, 0, 0], target=[scale, 0, 0], up=[0, 0, scale])
    elif fault == "parallel_projection":
        view["projection"] = "orthographic"
        camera.update(vertical_fov_deg=None, parallel_height=12)

    data = rfc8785.dumps(item)
    other = sha256(data).hexdigest()
    with (folder / (other + ".json")).open("xb") as f:
        f.write(data)
    ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
    before = {p.name: p.read_bytes() for p in folder.iterdir()}

    def deny(*args, **kwargs):
        pytest.fail("只读查询不应打开当前素材或登记")

    monkeypatch.setattr(c, "registry", deny)
    monkeypatch.setattr(c.archive, "read", deny)
    if fault in ("intact", "small_valid", "large_valid", "parallel_projection"):
        assert not c.history(pid, other)["executable"]
    else:
        with pytest.raises(ProjectError, match="^STATE_INCONSISTENT$"):
            c.history(pid, other)
    # 原文生图记录允许单独附带参考，不能要求其请求含图生图字段。
    assert not c.history(pid, key)["executable"]
    assert before == {p.name: p.read_bytes() for p in folder.iterdir()}


@pytest.mark.parametrize("scale", [1e-200, 1.0, 1e200])
def test_camera_direction_is_scale_independent(sample, scale):
    c, pid, bid, view = sample
    camera = view["camera"]
    camera.update(position=[0, 0, 0], target=[scale, scale, scale], up=[scale, scale, scale])
    with pytest.raises(ProjectError, match="^PARAMETER_INVALID$"):
        c.save(pid, bid, 1, LINE, {}, view["source_view_id"])
    camera["up"] = [0, 0, scale]
    key = c.save(pid, bid, 1, LINE, {}, view["source_view_id"])
    assert c.load(pid, key)["reference"]["view"]["camera"] == camera
    assert not c.history(pid, key)["executable"]


@pytest.mark.parametrize("reference", [False, True])
@pytest.mark.parametrize("missing", [False, True])
def test_configuration_changed_during_replay(sample, monkeypatch, reference, missing):
    c, pid, bid, view = sample
    key = c.save(pid, bid, 1, LINE, {}, view["source_view_id"] if reference else None)
    target = c.archive.ws.scope(pid, "tasks") / (key + ".json")
    raw = target.read_bytes()
    build = c.build

    def changed(*args, **kwargs):
        result = build(*args, **kwargs)
        if missing:
            target.unlink()
        else:
            target.write_bytes(raw[:-1] + b" ")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(c, "build", changed)
        with pytest.raises(ProjectError, match="^REF_MISSING$" if missing else "^DIGEST_MISMATCH$"):
            c.load(pid, key)
    if missing:
        assert not target.exists()
    else:
        assert target.read_bytes() != raw
    target.write_bytes(raw)
    assert (c.load(pid, key)["reference"] is not None) == reference


@pytest.mark.parametrize("which", ["original", "normalized"])
def test_revoke_during_last_snapshot_check(sample, monkeypatch, which):
    c, pid, bid, view = sample
    key = c.save(pid, bid, 1, LINE, {}, view["source_view_id"])
    asset = (view if which == "original" else view["normalization"])["asset_id"]
    stored = c._stored
    checks = []

    def revoke(*args):
        item = stored(*args)
        checks.append(True)
        if len(checks) == 2:
            c.archive.revoke(pid, asset)
        return item

    monkeypatch.setattr(c, "_stored", revoke)
    with pytest.raises(ProjectError, match="^AUTH_DENIED$"):
        c.load(pid, key)
    assert len(checks) == 2
    assert c.history(pid, key)["executable"] is False

"""只使用合成几何与一次性 R04c 项目。"""
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from itertools import product
from unittest.mock import patch

import numpy as np
import pytest
from PIL import Image

from packages.A.R04c import demo
from packages.A.R07c import __main__ as proof
from packages.A.R07c import light
from packages.A.R16b.projects import ProjectError
from packages.B.R04a import common


@pytest.mark.parametrize("sun", [(1, 2, 0), (1, 0, -1), [np.nan, 1, 2], (0, np.inf, 1), [1]])
def test_invalid_sun(sun):
    with pytest.raises(ValueError):
        light.direction(sun)


@pytest.mark.parametrize("vector,expected", [
    ((0, 0, 1), [0, 1, 0, 0]),
    ((1, 0, 1), [1, 1, 0, 0]),
    ((0, -1, 1), [0, 1, 0, 1]),
    ((-1, 0, 1), [0, 1, 1, 0]),
])
def test_axis_parallel_and_scale(vector, expected):
    for scale in (1, 5):
        observed = light.blocked([-1, 1, 3, 1], [1, 1, 1, 3], (2, 2, 1), np.array(vector) * scale)
        assert observed.tolist() == expected


def test_interval_overlap_and_height():
    # 两轴分别命中，但参数区间不相交时不能算受影。
    assert not light.blocked(-3, 1, (2, 2, 8), (1, 1, 1))
    assert light.blocked(-3, -2, (2, 2, 4), (1, 1, 1))
    assert not light.blocked(-3, -2, (2, 2, 2), (1, 1, 1))


def scene(case):
    rh = case.startswith("RH")
    meta = demo.rh(case) if rh else demo.su(case)
    if rh:
        meta["variant_id"] = None
    meta["view_type"] = "perspective" if case.endswith("-P") else "axon"
    camera = (demo.rhino if rh else demo.sketchup).describe(meta)["camera"]
    size = meta["image_size"]
    norm = common.fit(dict(size, x=0, y=0), dict(width=1024, height=1024))
    return camera, size, norm, light.dimensions(case)


def polygon_reference(camera, size, norm, box, vector):
    # 与地面射线相交法独立：沿光向把八角投到地面，逐条支持边测试像素中心。
    points = []
    for x, y, z in product(*[(0, extent) for extent in box]):
        ground = (x - z * vector[0] / vector[2], y - z * vector[1] / vector[2], 0)
        points.append(common.forward(norm, common.project(camera, size, ground)))
    yy, xx = np.ogrid[:1024, :1024]
    selected = np.ones((1024, 1024), dtype=bool)
    for ax, ay in points:
        for bx, by in points:
            if (ax, ay) == (bx, by):
                continue
            dx, dy = bx - ax, by - ay
            if all(dx * (v - ay) >= dy * (u - ax) - 1e-8 for u, v in points):
                selected &= dx * (yy + .5 - ay) >= dy * (xx + .5 - ax) - 1e-8
    return selected


@pytest.mark.parametrize("case,key", list(product(proof.CASES, light.LIGHTS)))
def test_pixel_centers_against_ground_polygon(case, key):
    args = scene(case)
    vector = light.LIGHTS[key]["direction"]
    mask = light.shadow(*args, vector)
    polygon = polygon_reference(*args, vector)
    assert mask.any() and (~mask).any()
    assert np.array_equal(mask, polygon)


@pytest.mark.parametrize("case", proof.CASES)
def test_inverse_on_ground(case):
    cam, size, norm, box = scene(case)
    points = [(0, 0, 0), (box[0], box[1], 0), (box[0] * .35, box[1] * .48, 0)]
    uv = np.array([common.forward(norm, common.project(cam, size, p)) for p in points])
    x, y, valid = light.ground(cam, size, norm, uv[:, 0], uv[:, 1])
    assert valid.all()
    np.testing.assert_allclose(np.stack((x, y), axis=1), np.array(points)[:, :2], rtol=0, atol=1e-7)


def test_do_not_clip_sun_or_padding():
    with pytest.raises(ValueError, match="有效范围"):
        light.shadow(*scene("SU-P"), (.8, .5, 1))


def test_parallel_above_horizon():
    cam, size, norm, _ = scene("RH-O")
    cam = dict(cam, target=[*cam["target"][:2], cam["position"][2] + 200])
    _, _, valid = light.ground(cam, size, norm, np.array([512.]), np.array([512.]))
    assert not valid.any()


def test_pairs_and_exercises():
    bundle = proof.build()
    assert len(bundle["rows"]) == len(set(r["id"] for r in bundle["rows"])) == 8
    seen = set()
    for case in proof.CASES:
        normal, wrong = [r for r in bundle["rows"] if r["spec"]["source"]["case"] == case]
        a, b = normal["spec"], wrong["spec"]
        assert a["example"] == "normal" and b["example"] == "exercise"
        assert both_simulated(a, b)
        assert a["source"] == b["source"] and a["expected"] == b["expected"]
        assert all(a["hashes"][k] == b["hashes"][k] for k in ("parent", "left", "maskA", "maskB"))
        for row in (normal, wrong):
            assert proof.seal(row["spec"]) == row["id"]

        def image(role, spec=a):
            h = spec["hashes"][role]
            seen.add(h)
            raw = b64decode(bundle["images"][h], validate=True)
            assert sha256(raw).hexdigest() == h
            with Image.open(BytesIO(raw), formats=["PNG"]) as im:
                assert im.size == (1024, 1024)
                return np.array(im)

        p, left, right, fault = image("parent"), image("left"), image("right"), image("right", b)
        m, n = image("maskA"), image("maskB")
        assert set(np.unique(m)) == set(np.unique(n)) == {0, 255}
        m, n = m > 0, n > 0
        assert a["expected"] == dict(A=m.sum(), B=n.sum(), common=(m & n).sum(), disagreement=(m ^ n).sum())
        assert m.any() and n.any() and (m ^ n).any()
        assert all(np.array_equal(frame[:45], p[:45]) for frame in (left, right, fault))
        assert np.array_equal(fault[m], left[m]) and np.array_equal(fault[n & ~m], p[n & ~m])
        x, y = b["artifact"]
        patch = np.zeros_like(m)
        patch[y-5:y+6, x-5:x+6] = True
        assert patch.sum() == 121 and (fault[patch] == [194, 36, 116]).all()
        assert np.array_equal(np.any(fault != right, axis=2), (m ^ n) | patch)
        assert not (patch & (m | n)).any()
    assert seen == set(bundle["images"])


def both_simulated(a, b):
    return all(s["source"]["simulated"] is True and s["source"]["attempt"] == 1 for s in (a, b))


@pytest.fixture
def project(tmp_path):
    flow, pid = demo.project(tmp_path)
    try:
        yield flow, pid, *proof._simulate(flow, pid, "RH-P")
    finally:
        flow.archive.ws.store.engine.dispose()


@pytest.mark.parametrize("role", ["original", "normalized", "output"])
def test_revocation_during_render(project, role, monkeypatch):
    flow, pid, key, run, raw = project
    view = flow.configs.load(pid, key)["reference"]["view"]
    output = flow._bound(pid, key).read(pid, run)["output"]["asset_id"]
    aid = dict(original=view["asset_id"], normalized=view["normalization"]["asset_id"], output=output)[role]
    monkeypatch.setattr(proof, "_pair", lambda *_: flow.archive.revoke(pid, aid))
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        proof._read(flow, pid, "RH-P", key, run, raw)


@pytest.mark.parametrize("case", ["RH-O", "SU-P", "RH-P"])
def test_wrong_camera_or_original(project, case):
    flow, pid, key, run, raw = project
    with pytest.raises(ValueError, match="不符"):
        proof._read(flow, pid, case, key, run, raw + b"x" if case == "RH-P" else raw)


def test_refuse_overwrite(tmp_path, monkeypatch):
    out = tmp_path / "prior.html"
    out.write_bytes(b"preserved")
    monkeypatch.setattr(proof, "build", lambda: pytest.fail("文件已存在"))
    with patch("sys.argv", ["pair", str(out)]), pytest.raises(SystemExit):
        proof.main()
    assert out.read_bytes() == b"preserved"


def test_parent_seed(project):
    flow, pid, key, run, raw = project
    jobs = flow._bound(pid, key)
    parent = jobs.read(pid, run)["output"]["asset_id"]
    png = flow.archive.read(pid, parent)[1]
    for i, settings in enumerate(([], [dict(name="seed", known=True, value=43)],
                                 [dict(name="seed", known=True, value=42.0)])):
        rid = flow.submit(pid, key, f"seed-{i}")[0]["run"]["run_id"]
        jobs.receive(pid, rid, 1, f"test-{i}", png=png, settings=settings)
        with pytest.raises(ValueError, match="种子"):
            proof._read(flow, pid, "RH-P", key, rid, raw)
    config = flow.configs.load(pid, key)
    brief = config["request"]["brief"]
    view = config["reference"]["view"]
    key = flow.configure(pid, brief["design_brief_id"], 1, view["source_view_id"], 43)
    rid = flow.submit(pid, key, "other-request")[0]["run"]["run_id"]
    flow.execute(pid, key, rid, 1)
    with pytest.raises(ValueError, match="种子"):
        proof._read(flow, pid, "RH-P", key, rid, raw)


def test_parent_attempt_identity_and_late_receipt(tmp_path):
    import json
    from packages.A.R16e.jobs import failure

    flow, pid = demo.project(tmp_path)
    try:
        key, rid, raw = proof._simulate(flow, pid, "RH-P")

        def read_parent(task):
            return proof._read(flow, pid, "RH-P", key, task, raw)[0][0]["spec"]["source"]

        def write_record(data):
            with flow.archive.ws.store.engine.begin() as db:
                assert db.exec_driver_sql(
                    "UPDATE runs SET record=? WHERE project_id=? AND run_id=?", (data, pid, rid)
                ).rowcount == 1

        with flow.archive.ws.store.engine.connect() as db:
            original = db.exec_driver_sql(
                "SELECT record FROM runs WHERE project_id=? AND run_id=?", (pid, rid)
            ).scalar_one()
        for field, value in (("attempt", True), ("attempt", 1.0), ("result", True), ("result", 1.0),
                             ("output", True), ("output", 1.0), ("simulated", 1), ("simulated", "false"),
                             ("missing", None), ("origin", None), ("empty", None)):
            changed = json.loads(original)
            if field == "missing":
                del changed["output"]
            elif field == "empty":
                changed["output"] = None
            elif field == "origin":
                changed["output"]["origin"] = {}
            elif field == "attempt":
                changed["run"]["attempts"][0]["attempt_no"] = value
            elif field == "output":
                changed["output"]["origin"]["attempt_no"] = value
            elif field == "result":
                changed["result"]["attempt_no"] = value
            else:
                changed["result"]["simulated"] = value
            write_record(json.dumps(changed))
            with pytest.raises((ValueError, ProjectError)):
                read_parent(rid)
        write_record(original)
        assert read_parent(rid)["attempt"] == 1

        again = flow.submit(pid, key, "check-second")[0]["run"]["run_id"]
        jobs = flow._bound(pid, key)
        jobs.receive(pid, again, 1, "first-error", error=failure())
        flow.retry(pid, key, again, 1)
        flow.execute(pid, key, again, 2)
        jobs.receive(pid, again, 1, "late-first", png=b"late")
        source = read_parent(again)
        assert source["attempt"] == 2 and source["seed"] == 42 and source["simulated"] is True
    finally:
        flow.archive.ws.store.engine.dispose()

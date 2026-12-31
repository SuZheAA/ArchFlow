"""仅用内存像素、自造相机及一次性项目测试。"""
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from unittest.mock import patch

import numpy as np
from PIL import Image
import pytest

from packages.A.R04c.demo import project
from packages.A.R16b.projects import ProjectError
from packages.A.R07a import __main__ as proof
from packages.A.R07a.material import binding, differences, replace


def grid():
    image = np.full((16, 17, 3), 53, dtype=np.uint8)
    mask = np.zeros((16, 17), dtype=bool)
    mask[3:8, 9:13] = True
    return image, mask


@pytest.mark.parametrize("material", ["oak", "brick"])
def test_only_mask_changes(material):
    parent, mask = grid()
    snapshot = mask.copy()
    candidate = replace(parent, mask, material)
    assert np.array_equal(candidate, replace(parent, mask, material))
    assert np.array_equal(parent[~mask], candidate[~mask])
    assert np.all(parent == 53) and np.array_equal(mask, snapshot)
    report, _ = differences(parent, mask, candidate)
    assert report == dict(inside=20, outside=0, selected=20, total=20, regions=[])


def test_order_diagonal_islands_hole_and_single_channel():
    parent, mask = grid()
    result = parent.copy()
    outside = [(4, 0), (5, 1), (16, 0), (1, 9), (2, 9), (3, 9),
               (1, 10), (3, 10), (1, 11), (2, 11), (3, 11)]
    for x, y in outside + [(9, 4)]:
        result[y, x, 2] += 1
    report, overlay = differences(parent, mask, result)
    assert report == dict(inside=1, outside=11, selected=20, total=12, regions=[
        dict(id=1, point=[4, 0], pixels=2, box=[4, 0, 6, 2]),
        dict(id=2, point=[16, 0], pixels=1, box=[16, 0, 17, 1]),
        dict(id=3, point=[1, 9], pixels=8, box=[1, 9, 4, 12])])
    assert not overlay[10, 2].any()
    assert overlay[4, 9].tolist() == [27, 169, 161]
    assert all(overlay[y, x].tolist() == [245, 92, 30] for x, y in outside)


@pytest.mark.parametrize("change", ["mask-type", "empty", "all", "transpose", "alpha", "float", "size", "texture"])
def test_refuse_ambiguous_inputs(change):
    a, m = grid()
    if change == "mask-type":
        m = m.astype(np.uint8)
    if change in ("empty", "all"):
        m[:] = change == "all"
    if change == "transpose":
        m = m.T
    if change == "alpha":
        a = np.dstack([a, m.astype(np.uint8)])
    if change == "float":
        a = a.astype(float)
    if change == "size":
        a = np.zeros((1025, 17, 3), dtype=np.uint8)
        m = np.zeros(a.shape[:2], dtype=bool)
        m[0] = True
    with pytest.raises(ValueError):
        replace(a, m, "unknown" if change == "texture" else "oak")


@pytest.mark.parametrize("candidate", [None, np.zeros((16, 17, 3)), np.zeros((15, 17, 3), dtype=np.uint8)])
def test_no_implicit_candidate_conversion(candidate):
    with pytest.raises(ValueError):
        differences(*grid(), candidate)


def test_binding_not_just_changed_coordinates():
    a, m = grid()
    b = a.copy()
    b[m] += 1
    count, picture = differences(a, m, b)
    assert differences(b, m, a)[0] == count
    src = dict(face="front", material="brick")
    raw = dict(parent=a.tobytes(), mask=m.tobytes(), candidate=b.tobytes(), changes=picture.tobytes())
    original = binding(src, count, raw)[0]
    for other in (dict(raw, parent=raw["candidate"], candidate=raw["parent"]), dict(raw, mask=(~m).tobytes())):
        assert binding(src, count, other)[0] != original
    assert binding(dict(src, face="roof"), count, raw)[0] != original


def test_all_plates_match_independent_pixel_counts():
    package = proof.build()
    assert len(package["rows"]) == 24 == len({r["id"] for r in package["rows"]})
    for row in package["rows"]:
        source, counts = row["source"], row["summary"]
        assert source["simulated"] is True and source["attempt"] == 1 and source["seed"] == 42
        assert source["case"] in proof.CASES
        images = {}
        for role, expected in row["hashes"].items():
            raw = b64decode(package["images"][expected], validate=True)
            assert sha256(raw).hexdigest() == expected
            with Image.open(BytesIO(raw)) as image:
                assert image.size == (1024, 1024)
                images[role] = np.asarray(image)
        changed = (images["parent"] != images["candidate"]).max(axis=2)
        selection = images["mask"] == 255
        assert set(np.unique(images["mask"]).tolist()) == {0, 255}
        assert not changed[:45].any()
        assert int(selection.sum()) == counts["selected"]
        assert int(changed[selection].sum()) == counts["inside"] > 0
        assert int(changed[~selection].sum()) == counts["outside"]
        assert int(changed.sum()) == counts["total"]
        assert np.array_equal(images["changes"].max(axis=2) > 0, changed)
        if source["material"] == "fault":
            assert [c["pixels"] for c in counts["regions"]] == [91, 60, 1]
            assert counts["outside"] == 152
        else:
            assert counts["regions"] == [] and counts["outside"] == 0
    assert "/*BUNDLE*/" not in proof.page(package)


@pytest.mark.parametrize("role", ["original", "normalized", "output"])
def test_revoke_during_comparison(tmp_path, role, monkeypatch):
    flow, pid = project(tmp_path)
    try:
        key, run = proof._fixtures(flow, pid, "RH-P")
        view = flow.configs.load(pid, key)["reference"]["view"]
        output = flow._bound(pid, key).read(pid, run)["output"]["asset_id"]
        aid = dict(original=view["asset_id"], normalized=view["normalization"]["asset_id"], output=output)[role]
        monkeypatch.setattr(proof, "_variants", lambda *_: flow.archive.revoke(pid, aid))
        with pytest.raises(ProjectError, match="AUTH_DENIED"):
            proof._plate(flow, pid, key, run, "RH-P")
    finally:
        flow.archive.ws.store.engine.dispose()


@pytest.mark.parametrize("case", ["RH-O", "SU-P", "RH-typo-P"])
def test_swapped_projection_or_host(tmp_path, case):
    flow, pid = project(tmp_path)
    try:
        key, run = proof._fixtures(flow, pid, "RH-P")
        with pytest.raises(ValueError, match="父图来源"):
            proof._plate(flow, pid, key, run, case)
    finally:
        flow.archive.ws.store.engine.dispose()


def test_preserve_existing_file(tmp_path, monkeypatch):
    path = tmp_path / "kept.html"
    path.write_bytes(b"keep")
    monkeypatch.setattr(proof, "build", lambda: pytest.fail("不应启动"))
    with patch("sys.argv", ["proof", str(path)]), pytest.raises(SystemExit):
        proof.main()
    assert path.read_bytes() == b"keep"


def test_parent_seed(tmp_path):
    flow, pid = project(tmp_path)
    try:
        key, run = proof._fixtures(flow, pid, "RH-P")
        jobs = flow._bound(pid, key)
        parent = jobs.read(pid, run)["output"]["asset_id"]
        png = flow.archive.read(pid, parent)[1]
        for i, settings in enumerate(([], [dict(name="seed", known=True, value=43)],
                                     [dict(name="seed", known=True, value=42.0)])):
            rid = flow.submit(pid, key, f"seed-{i}")[0]["run"]["run_id"]
            jobs.receive(pid, rid, 1, f"test-{i}", png=png, settings=settings)
            with pytest.raises(ValueError, match="种子"):
                proof._plate(flow, pid, key, rid, "RH-P")
        config = flow.configs.load(pid, key)
        brief = config["request"]["brief"]
        view = config["reference"]["view"]
        key = flow.configure(pid, brief["design_brief_id"], 1, view["source_view_id"], 43)
        rid = flow.submit(pid, key, "other-request")[0]["run"]["run_id"]
        flow.execute(pid, key, rid, 1)
        with pytest.raises(ValueError, match="种子"):
            proof._plate(flow, pid, key, rid, "RH-P")
    finally:
        flow.archive.ws.store.engine.dispose()


def test_parent_attempt_identity_and_late_receipt(tmp_path):
    import json
    from packages.A.R16e.jobs import failure

    flow, pid = project(tmp_path)
    try:
        key, rid = proof._fixtures(flow, pid, "RH-P")

        def read_parent(task):
            return proof._plate(flow, pid, key, task, "RH-P")[0][0]["source"]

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

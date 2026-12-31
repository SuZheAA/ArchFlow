"""只在临时项目和自造色块上检验映射、归属与中途撤权。"""
from base64 import b64decode
from copy import deepcopy
from dataclasses import replace
import sys

import numpy as np
import pytest

from packages.A.R16b.projects import ProjectError
from packages.A.R07b import __main__ as app
from packages.A.R07b.palette import ORIGIN, PALETTES, PURPOSE, SURFACES, board, digest, png, reference, register, rgb, seal, transfer


@pytest.fixture()
def local(tmp_path):
    flow, pid = app.demo.project(tmp_path)
    try:
        yield flow, pid
    finally:
        flow.archive.ws.store.engine.dispose()


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    flow, pid = app.demo.project(tmp_path_factory.mktemp("studio"))
    try:
        tasks = {c: app.simulate(flow, pid, c) for c in app.CASES}
        permits = [register(flow.archive, pid, k) for k in PALETTES]
        bundle = app.collect(flow, pid, tasks, permits)
        yield flow, pid, tasks, permits, bundle
    finally:
        flow.archive.ws.store.engine.dispose()


@pytest.mark.parametrize("case", app.CASES)
def test_paired_pixels(generated, case):
    flow, pid, tasks, _, bundle = generated
    meta, parent, standard, source, n, _ = app.read_case(flow, pid, case, tasks[case])
    base = rgb(parent, (1024, 1024))
    norm = rgb(standard, (1024, 1024))
    x, y = n["offset"]["x"], n["offset"]["y"]
    w, h = n["scaled_size"]["width"], n["scaled_size"]["height"]
    untouched = np.ones((1024, 1024), dtype=bool)
    untouched[max(45, y):y+h, x:x+w] = False
    selected = [r for r in bundle["rows"] if r["spec"]["case"] == case]
    assert len(selected) == 2 and len(bundle["images"]) == 14
    for row, palette in zip(selected, PALETTES, strict=True):
        s = row["spec"]
        assert seal(s) == row["id"] and s["palette"] == palette
        assert all(s[k] == v for k, v in meta.items())
        assert s["swatch"] == digest(board(palette))
        assert s["seed"] == 42 and s["view"] and s["normalization"] == seal(n)
        assert b64decode(bundle["images"][s["parent"]]) == parent
        proof = b64decode(bundle["images"][s["output"]], validate=True)
        assert digest(proof) == s["output"]
        result = rgb(proof, (1024, 1024))
        assert np.array_equal(base[untouched], result[untouched])
        left, top, span = s["crop"]
        assert 0 <= left <= 1024-span and 0 <= top <= 1024-span and span > 0
        for i, code in enumerate(SURFACES):
            mask = np.all(norm == list(bytes.fromhex(code)), axis=2)
            mask[:45] = False
            assert mask.sum() == s["counts"][i]
            if 1 <= i <= 6:
                assert mask[top:top+span, left:left+span].sum() == mask.sum()
            if i == 2:
                # 对平坦墙面独立核算亮度增量，远离插值边缘。
                for j in (0, 1):
                    mask &= np.roll(mask, 6, axis=j) & np.roll(mask, -6, axis=j)
                assert mask.sum() > 100
                flat = np.argwhere(mask)
                yy, xx = flat[len(flat) // 2]
                delta = (sum(map(int, base[yy, xx])) // 3 - 160) // 8
                expected = [min(255, max(0, x+delta)) for x in bytes.fromhex(PALETTES[palette][i])]
                assert result[yy, xx].tolist() == expected
        if case == "SU-P":
            assert s["counts"][5] == 0
    first, second = (r["spec"] for r in selected)
    assert first["parent"] == second["parent"] and first["crop"] == second["crop"]
    assert first["output"] != second["output"] and selected[0]["id"] != selected[1]["id"]


@pytest.mark.parametrize("field", ["project", "asset", "palette", "purpose", "snapshot"])
def test_permit_binding(local, field):
    flow, pid = local
    good = register(flow.archive, pid, "clay")
    duplicate = register(flow.archive, pid, "clay")
    assert reference(flow.archive, pid, good)[1] == reference(flow.archive, pid, duplicate)[1]
    invalid = {"asset": duplicate.asset, "palette": "tide"}.get(field, "wrong")
    with pytest.raises(ValueError):
        reference(flow.archive, pid, replace(good, **{field: invalid}))


@pytest.mark.parametrize("which", ["local", "external", "expiry", "revoked", "purpose", "origin", "digest", "bytes"])
def test_fresh_snapshot_alone_is_not_authority(local, monkeypatch, which):
    flow, pid = local
    good = register(flow.archive, pid, "clay")
    row, data = reference(flow.archive, pid, good)
    assert row["origin"]["declared_source"] == ORIGIN
    changes = {"local": ("local_use", "denied"), "external": ("external_processing", "allowed"),
               "expiry": ("expires_at", "2000-01-01T00:00:00Z"), "revoked": ("revoked_at", "2000-01-01T00:00:00Z"),
               "purpose": ("authorization_ref", PURPOSE + "-other")}
    if which in changes:
        key, val = changes[which]
        row["rights"][key] = val
    elif which == "origin":
        row["origin"]["declared_source"] = "unknown"
    elif which == "digest":
        row["sha256"] = "0"*64
    else:
        data = board("tide")
        row["sha256"] = digest(data)
    monkeypatch.setattr(flow.archive, "read", lambda *_: (row, data))
    with pytest.raises((ValueError, ProjectError)):
        reference(flow.archive, pid, replace(good, snapshot=seal(row)))


@pytest.mark.parametrize("change", ["host", "projection", "digest", "unknown"])
def test_wrong_task(generated, change):
    flow, pid, tasks, _, _ = generated
    case = {"host": "SU-P", "projection": "RH-O", "unknown": "X"}.get(change, "RH-P")
    key, run, raw = tasks["RH-P"]
    with pytest.raises(ValueError):
        app.read_case(flow, pid, case, (key, run, "0"*64 if change == "digest" else raw))


def test_normalization(generated):
    flow, pid, tasks, _, _ = generated
    _, parent, standard, raw, n, _ = app.read_case(flow, pid, "RH-P", tasks["RH-P"])
    with pytest.raises(ValueError, match="归一"):
        transfer(parent, parent, board("clay"), raw, n)
    bad = deepcopy(n)
    bad["offset"]["y"] += 1
    with pytest.raises(ValueError, match="归一"):
        transfer(parent, standard, board("clay"), raw, bad)
    with pytest.raises(ValueError, match="尺寸"):
        transfer(parent, standard, parent, raw, n)
    original = rgb(raw, app.demo.RHS)
    original[20, 20] = [1, 2, 3]
    from packages.B.R04a.common import render
    from PIL import Image
    with pytest.raises(ValueError, match="已知"):
        transfer(parent, render(Image.fromarray(original), n), board("clay"), png(original), n)


@pytest.mark.parametrize("target", ["original", "normalized", "parent", "reference", "other_write"])
def test_last_frame_invalidates_first(local, target, monkeypatch):
    flow, pid = local
    tasks = {c: app.simulate(flow, pid, c) for c in app.CASES}
    permits = [register(flow.archive, pid, k) for k in PALETTES]
    rows = app.read_case(flow, pid, "RH-P", tasks["RH-P"])[-1]
    assets = dict(zip(("original", "normalized", "parent"), (r["asset_id"] for r in rows), strict=True))
    assets["reference"] = permits[0].asset
    calls = []

    def change(*args):
        calls.append(True)
        if len(calls) == 8:
            if target == "other_write":
                register(flow.archive, pid, "clay")
            else:
                flow.archive.revoke(pid, assets[target])
        return b"fixture", [1]*8, [0, 0, 1024]

    monkeypatch.setattr(app, "transfer", change)
    with pytest.raises((ValueError, ProjectError)) as caught:
        app.collect(flow, pid, tasks, permits)
    assert len(calls) == 8
    assert str(caught.value) == ("生成期间登记已变化" if target == "other_write" else "AUTH_DENIED")


def test_cli_no_overwrite(tmp_path, monkeypatch):
    existing = tmp_path / "keep.html"
    existing.write_bytes(b"untouched")
    monkeypatch.setattr(app, "build", lambda: pytest.fail("must refuse before building"))
    for path in (existing, tmp_path / "wrong.txt"):
        monkeypatch.setattr(sys, "argv", ["style", str(path)])
        with pytest.raises(SystemExit) as exc:
            app.main()
        assert exc.value.code == 2
    assert existing.read_bytes() == b"untouched"


def test_parent_seed(local):
    flow, pid = local
    key, run, digest = app.simulate(flow, pid, "RH-P")
    jobs = flow._bound(pid, key)
    parent = jobs.read(pid, run)["output"]["asset_id"]
    png = flow.archive.read(pid, parent)[1]
    for i, settings in enumerate(([], [dict(name="seed", known=True, value=43)],
                                 [dict(name="seed", known=True, value=42.0)])):
        rid = flow.submit(pid, key, f"seed-{i}")[0]["run"]["run_id"]
        jobs.receive(pid, rid, 1, f"test-{i}", png=png, settings=settings)
        with pytest.raises(ValueError, match="种子"):
            app.read_case(flow, pid, "RH-P", (key, rid, digest))


def test_parent_attempt_identity_and_late_receipt(tmp_path):
    import json
    from packages.A.R16e.jobs import failure

    flow, pid = app.demo.project(tmp_path)
    try:
        key, rid, signature = app.simulate(flow, pid, "RH-P")

        def read_parent(task):
            return app.read_case(flow, pid, "RH-P", (key, task, signature))[0]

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

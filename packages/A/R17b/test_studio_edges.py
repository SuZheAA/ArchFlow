"""仅用登记夹具核对校样库的条件预览。"""
import asyncio
from hashlib import sha256
from io import BytesIO

import pytest
from PIL import Image

from packages.A.R16e.jobs import Jobs
from packages.B.R05a import edge
from packages.A.R17b.test_studio import AUTH, case, client

ROUTE = "/api/studio/edges"


def request(key, **values):
    return {**dict(source=0, configuration=key, low=100, high=200, mode="overlay"), **values}


@pytest.mark.parametrize("kind", ["RH-P", "RH-O", "SU-P", "SU-O"])
def test_matches_r05a_no_submission_or_new_assets(tmp_path, kind):
    flow, pid, view, key, app = case(tmp_path, kind)
    archive = flow.archive
    original, _ = archive.read(pid, view["asset_id"])
    norm, png = archive.read(pid, view["normalization"]["asset_id"])
    before = archive.list(pid)
    was = flow.configs.load(pid, key)

    async def check():
        async with client(app) as c:
            assert (await c.post(ROUTE, json=request(key))).status_code == 403
            assert (await c.post(ROUTE, json=request(key),
                                 headers={"X-Preview": AUTH["X-Preview"]})).status_code == 403
            c.headers.update(AUTH)
            for low, high in [(100, 200), (30, 75), (32766, 32767)]:
                params = dict(edge.PX_CANNY, low_threshold=low, high_threshold=high)
                ids = dict(control_id="ctl_cannyone0001", asset_id="ast_edgeone0001",
                           created_at=norm["created_at"])
                raw = edge.extract(view, original, norm, png, params, ids)["control_png"]
                assert raw
                for mode in ("edges", "overlay"):
                    resp = await c.post(ROUTE, json=request(key, low=low, high=high, mode=mode))
                    assert resp.status_code == 200 and resp.headers["content-type"] == "image/png"
                    assert resp.headers["cache-control"] == "no-store"
                    assert resp.headers["x-edge-request"] == f"{key}:{low}:{high}:{mode}"
                    assert resp.headers["x-edge-sha256"] == sha256(raw).hexdigest()
                    count = Image.open(BytesIO(raw)).histogram()[255]
                    assert int(resp.headers["x-edge-pixels"]) == count
                    if high == 32767:
                        assert count == 0
                    assert resp.headers["x-image-sha256"] == sha256(resp.content).hexdigest()
                    assert resp.content == (raw if mode == "edges" else edge.overlay(png, raw))
            assert (await c.get("/api/count")).json() == 0

    asyncio.run(check())
    assert archive.list(pid) == before
    assert Jobs(archive.ws).list(pid) == []
    assert flow.configs.load(pid, key) == was and was["request"]["controls"] == []


def test_refuse_mismatches_before_calculation(tmp_path, monkeypatch):
    _, _, _, key, app = case(tmp_path)
    monkeypatch.setattr(edge, "extract", lambda *a: pytest.fail("无效请求不能计算"))

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            for changed in (dict(low=True), dict(high="200"), dict(low=1.5), dict(low=-1),
                            dict(high=32768), dict(mode="depth"), dict(asset="not-accepted"),
                            dict(source=-1), dict(configuration="abc")):
                r = await c.post(ROUTE, json=request(key, **changed))
                assert r.status_code == 422 and not r.content
            for changed in (dict(low=200), dict(high=50), dict(source=1), dict(configuration="a"*64)):
                r = await c.post(ROUTE, json=request(key, **changed))
                assert r.status_code == 409 and not r.content

    asyncio.run(check())


@pytest.mark.parametrize("fault", ["original", "normalized", "corrupt", "recheck", "late"])
def test_no_bytes_after_change(tmp_path, monkeypatch, fault):
    flow, pid, view, key, app = case(tmp_path)
    norm = view["normalization"]["asset_id"]
    overlay = edge.overlay
    if fault == "recheck":
        monkeypatch.setattr(edge, "recheck", lambda *a: [{"code": "CONTROL_MISMATCH"}])
    elif fault == "late":
        load = flow.configs.load
        calls = 0

        def revoke_at_return(*args):
            nonlocal calls
            calls += 1
            config = load(*args)
            if calls == 2:
                flow.archive.revoke(pid, norm)
            return config

        monkeypatch.setattr(flow.configs, "load", revoke_at_return)
    else:
        def change(*args):
            data = overlay(*args)
            if fault == "corrupt":
                target = flow.archive.ws.scope(pid, "files") / norm
                target.write_bytes(b"!" * target.stat().st_size)
            else:
                flow.archive.revoke(pid, norm if fault == "normalized" else view["asset_id"])
            return data

        monkeypatch.setattr(edge, "overlay", change)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            r = await c.post(ROUTE, json=request(key))
            assert r.status_code == 409 and not r.content and "x-edge-sha256" not in r.headers

    asyncio.run(check())

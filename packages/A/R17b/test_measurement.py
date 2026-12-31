"""仅使用自造的登记图与坐标。"""
import asyncio
import json

import pytest

from packages.A.R04c.test_workflow import project
from packages.A.R17b.measure_check import synthetic
from packages.A.R17b.measurement import FORMAT, Projects, Workflow, compare, load_pair, measure
from packages.A.R17b.test_studio import AUTH, client


def case(root, prefix="RH"):
    writer, pid = project(root)
    keys = [synthetic(writer, pid, prefix + suffix) for suffix in ("-P", "-O")]
    flow = Workflow(Projects(root, read_only=True).for_owner("local"))
    return writer, flow, pid, keys


@pytest.mark.parametrize("kind", ["RH", "SU"])
def test_originals(tmp_path, kind):
    writer, flow, pid, keys = case(tmp_path, kind)
    before = writer.archive.list(pid)
    with pytest.raises(ValueError):
        measure(writer, pid, keys, 8731, AUTH["X-Preview"])
    with pytest.raises(ValueError):
        measure(flow, pid, keys, 8731, "")
    app = measure(flow, pid, keys, 8731, AUTH["X-Preview"])

    async def check():
        url = "/api/points/"
        async with client(app) as c:
            assert (await c.get(url + "0")).status_code == 403
            c.headers.update(AUTH)
            assert (await c.get(url + "info", headers={"Origin": "null"})).status_code == 403
            assert (await c.post(url + "info")).status_code == 405
            assert (await c.get(url + "2")).status_code == 404
            menu = (await c.get(url + "info")).json()
            assert menu.keys() == {"format", "expires", "views"} and menu["expires"] > 0
            for i, item in enumerate(menu["views"]):
                assert item.keys() == {"host", "projection", "labels", "binding", "width", "height", "sha256"}
                assert len(item["labels"]) == 4
                assert item["projection"] == ("perspective", "orthographic")[i]
                image = await c.get(url + str(i))
                assert image.headers["cache-control"] == "no-store"
                assert image.headers["x-source"] == item["binding"]
                view = writer.configs.load(pid, keys[i])["reference"]["view"]
                assert image.content == writer.archive.read(pid, view["asset_id"])[1]
            assert writer.archive.list(pid) == before
            writer.archive.revoke(pid, view["asset_id"])
            for slot in ("info", "0", "1"):
                denied = await c.get(url + slot)
                assert denied.status_code == 409 and not denied.content

    asyncio.run(check())


def test_pair_and_late_revoke(tmp_path, monkeypatch):
    writer, flow, pid, keys = case(tmp_path)
    other = synthetic(writer, pid, "SU-O")
    wrong = synthetic(writer, pid, "RH-O", "b" * 64)
    unknown = synthetic(writer, pid, "RH-P", None)
    for pair in (keys[::-1], [keys[0], other], [keys[0], wrong], [unknown, keys[1]], keys[:1], keys * 2):
        with pytest.raises(ValueError):
            load_pair(flow, pid, pair)
    load = flow.configs.load
    first = load(pid, keys[0])["reference"]["view"]
    calls = []

    def revoke(*args):
        result = load(*args)
        calls.append(args)
        if len(calls) == 4:
            writer.archive.revoke(pid, first["asset_id"])
        return result

    monkeypatch.setattr(flow.configs, "load", revoke)
    with pytest.raises(ValueError):
        load_pair(flow, pid, keys)
    assert len(calls) == 4


def test_file_change_blocks_both(tmp_path):
    writer, flow, pid, keys = case(tmp_path)
    items, _ = load_pair(flow, pid, keys)
    asset = items[1][2]["view"]["asset_id"]
    target = writer.archive.ws.scope(pid, "files") / asset
    target.write_bytes(b"!" * target.stat().st_size)
    app = measure(flow, pid, keys, 8731, AUTH["X-Preview"])

    async def check():
        async with client(app) as c:
            res = await c.get("/api/points/0", headers=AUTH)
            assert res.status_code == 409 and not res.content

    asyncio.run(check())


def test_record(tmp_path):
    _, flow, pid, keys = case(tmp_path)
    items, _ = load_pair(flow, pid, keys)
    rows = [dict(binding=i["binding"], points=[list(a["source"]) for a in ref["view"]["anchors"]])
            for i, _, ref in items]
    record = dict(format=FORMAT, views=rows)

    def encode():
        return json.dumps(record).encode()

    rows[0]["points"][0][0] += .25
    rows[0]["points"][1] = None
    a, b = compare(items, encode())
    assert a["differences"][0]["source_px"] == pytest.approx(.25)
    assert a["differences"][0]["normalized_px"] > 0
    assert a["differences"][1]["normalized_px"] is None
    assert all(d["source_px"] == d["normalized_px"] == 0 for d in b["differences"])
    for invalid in (encode().replace(b'"views":', b'"views":[],"views":'), encode() + b" " * 8192,
                    json.dumps(dict(record, verified=True)).encode(),
                    json.dumps(dict(record, views=rows[::-1])).encode()):
        with pytest.raises(ValueError):
            compare(items, invalid)
    for bad in ([False, 0], [1, -1], [0, items[0][0]["height"]], [float("nan"), 0],
                [0, float("inf")], [0], rows[0]["points"][2], {}, "?", []):
        rows[0]["points"][0] = bad
        with pytest.raises(ValueError):
            compare(items, encode())


@pytest.mark.parametrize("slot", ["info", "0", "1"])
@pytest.mark.parametrize("phase", ["before_read", "during_read", "forward_then_back", "fresh_page", "unlimited"])
def test_measure_elapsed_budget(monkeypatch, slot, phase):
    """用进程内合成数据核对同一服务的期限，不修改系统时钟。"""
    from types import SimpleNamespace
    from packages.A.R17b import measurement as m

    clock = dict(wall=1000., tick=30.)
    monkeypatch.setattr(m, "time", lambda: clock["wall"], raising=False)
    monkeypatch.setattr(m, "monotonic", lambda: clock["tick"], raising=False)
    flow = SimpleNamespace(archive=SimpleNamespace(ws=SimpleNamespace(store=SimpleNamespace(read_only=True))))

    def pair(*args):
        if phase == "during_read":
            clock.update(wall=900., tick=40.)
        return [({"binding": "demo"}, b"test", {})] * 2, None if phase == "unlimited" else 1010.

    monkeypatch.setattr(m, "load_pair", pair)
    app = measure(flow, "demo", ("p", "o"), 8731, AUTH["X-Preview"])

    async def check():
        url = "/api/points/"
        async with client(app) as c:
            c.headers.update(AUTH)
            if phase == "forward_then_back":
                clock.update(wall=1009., tick=31.)
                assert (await c.get(url + "info")).status_code == 200
                clock.update(wall=950., tick=32.)
            elif phase == "fresh_page":
                clock.update(wall=900., tick=36.)
                menu = await c.get(url + "info")
                assert menu.status_code == 200 and menu.json()["expires"] == 1010.
                assert menu.headers["X-Preview-Remaining-Ms"] == "4000"
                assert (await c.get(url + slot)).status_code == 200
                clock.update(wall=900., tick=40.)
            elif phase != "during_read":
                clock.update(wall=900., tick=40.)
            result = await c.get(url + slot)
            if phase == "unlimited":
                assert result.status_code == 200
                assert (await c.get(url + "info")).json()["expires"] is None
            else:
                assert result.status_code == 409 and not result.content

    asyncio.run(check())

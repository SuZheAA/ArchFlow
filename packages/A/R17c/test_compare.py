"""成对核对不能泄露配置正文、跨项目或混用未保存的任务。"""
import asyncio

import httpx
import pytest

from packages.A.R08a.test_iterations import save, start, run
from packages.A.R16b.projects import ProjectError
from packages.A.R16g.test_templates import FIELDS
from packages.A.R17b.preview import Preview, application
from packages.A.R17c import reopen
from packages.A.R17c.test_reopen import prepared, Version


def test_pair_route(tmp_path, monkeypatch):
    h, pid, a, b = prepared(tmp_path)
    left, right = [Version(h.flow, pid, v) for v in (a, b)]
    ref = left.restore()["chain"][-1]["candidate"]
    panel = Preview(h.flow, pid, ref["configuration"], ref["run_id"])
    raw = left.restore()["images"]["original"][0]
    for name in ("submit", "retry", "execute", "configure"):
        monkeypatch.setattr(h.flow, name, lambda *a, **kw: pytest.fail("仅可回读"))
    app = application([left, right, panel], 8717, "local-test")

    async def check():
        origin = "http://127.0.0.1:8717"
        url = "/api/compare/0/1/summary"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as c:
            assert (await c.get(url)).status_code == 403
            c.headers.update({"X-Preview": "local-test", "Origin": origin})
            assert (await c.get(url, headers={"Origin": "null"})).status_code == 403
            assert (await c.post(url)).status_code == 405
            for i, j in ((0, 0), (1, 2), (2, 1), (-1, 0), (0, 3)):
                r = await c.get(f"/api/compare/{i}/{j}/summary")
                assert r.status_code == 409 and not r.content
            for i, j in ((0, 1), (1, 0)):
                r = await c.get(f"/api/compare/{i}/{j}/summary")
                assert r.headers["cache-control"] == "no-store"
                assert r.json() == dict(versions=[a, b] if i == 0 else [b, a], same=dict(
                    camera=True, normalized=True, template=True, prompt=True, model=True, settings=False))
            h.flow.archive.revoke(pid, raw["asset_id"])
            r = await c.get(url)
            assert r.status_code == 409 and not r.content

    asyncio.run(check())


def test_compare_prompt_and_snapshot_separately(tmp_path):
    h, pid = start(tmp_path)
    first = run(h, pid)
    view, brief = first[2]
    left = Version(h.flow, pid, save(h, pid, first))
    for seed, style in [(13, FIELDS["style"]), (17, "水彩画")]:
        changed = h.flow.templates.save(pid, dict(FIELDS, style=style))["brief"]
        assert brief["design_brief_id"] != changed["design_brief_id"]
        other = run(h, pid, seed, (view, changed))
        row = left.compare(Version(h.flow, pid, save(h, pid, other)))
        assert row["same"]["template"] is False
        assert row["same"]["prompt"] == (style == FIELDS["style"])
        assert row["same"]["settings"] is False


def test_different_flow_or_project_denied(tmp_path):
    h, pid, a, b = prepared(tmp_path / "one")
    other, _ = start(tmp_path / "two")
    left = Version(h.flow, pid, a)
    for invalid in [Version(other.flow, pid, b), Version(h.flow, h.ws.create("另一个")["project_id"], b)]:
        with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
            left.compare(invalid)


def test_same_bytes_second_registration(tmp_path):
    h, pid, a, b = prepared(tmp_path)
    left = Version(h.flow, pid, a)
    another = save(h, pid, run(h, pid, 29))
    right = Version(h.flow, pid, another)
    assert left.compare(right)["same"]["camera"]
    assert left.compare(right)["same"]["normalized"]
    assert not left.compare(right)["same"]["template"]
    assert left.compare(Version(h.flow, pid, b))["same"]["template"]


@pytest.mark.parametrize("field", ["original", "projection", "host", "camera", "normalized"])
def test_comparison_rules(tmp_path, monkeypatch, field):
    h, pid, a, b = prepared(tmp_path)
    left, right = [Version(h.flow, pid, v) for v in (a, b)]
    # 仅隔离对照规则，不改库。实际读取时两侧仍必须通过 restore。
    bundle = right.restore()
    if field in ("original", "normalized"):
        meta, data = bundle["images"][field]
        bundle["images"][field] = meta, data + b"!"
    elif field == "camera":
        bundle["view"]["camera"]["position"][0] += 1
    elif field == "host":
        bundle["view"]["host"]["kind"] = "sketchup"
    else:
        bundle["view"]["projection"] = "orthographic"
    monkeypatch.setattr(right, "restore", lambda: bundle)
    if field in ("camera", "normalized"):
        assert left.compare(right)["same"][field] is False
    else:
        with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
            left.compare(right)


def test_change_during_last_check(tmp_path, monkeypatch):
    h, pid, a, b = prepared(tmp_path)
    left, right = [Version(h.flow, pid, v) for v in (a, b)]
    output = left.restore()["images"]["output"][0]
    check = reopen._recheck

    def late(*args):
        check(*args)
        h.flow.archive.revoke(pid, output["asset_id"])

    monkeypatch.setattr(reopen, "_recheck", late)
    with pytest.raises(ProjectError, match="VERSION_STALE"):
        left.compare(right)

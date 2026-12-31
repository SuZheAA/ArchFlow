"""模板版本仅来自受信操作者点名的配置。"""
import asyncio
import json
import sys
from pathlib import Path
import tempfile

import pytest

from packages.A.R04c.test_workflow import FIELDS, project, ready
from packages.A.R08a.history import MIGRATIONS
from packages.A.R16b.projects import ProjectError
from packages.A.R16e.jobs import Jobs
from packages.A.R17b.studio import main, studio
from packages.A.R17b.test_studio import AUTH, client, body


def setup_project(root, prefix="RH"):
    flow, pid = project(root)
    view, brief, key = ready(flow, pid, prefix+"-P")
    _, _, other = ready(flow, pid, prefix+"-O")
    bid = brief["design_brief_id"]
    changed = flow.templates.save(pid, dict(FIELDS, style="水彩画"), bid, 1)
    second = flow.configure(pid, bid, changed["brief"]["version"], view["source_view_id"], 42)
    return flow, pid, [key, other], second


@pytest.mark.parametrize("prefix", ["SU", "RH"])
def test_menu_and_selection(tmp_path, prefix):
    flow, pid, keys, second = setup_project(tmp_path, prefix)
    jobs = Jobs(flow.archive.ws)
    before = jobs.list(pid)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], also_configurations=[(keys[0], second)])

    async def check():
        async with client(app) as c:
            path = "/api/studio/"
            assert (await c.get(path+"sources?menu=true")).status_code == 403
            c.headers.update(AUTH)
            assert (await c.get(path+"sources")).json() == 3
            menu = (await c.get(path+"sources?menu=true")).json()
            assert menu == [dict(view=0, index=0, version=1, configuration=keys[0]),
                            dict(view=0, index=2, version=2, configuration=second),
                            dict(view=1, index=1, version=1, configuration=keys[1])]
            base, revised = [(await c.get(path+f"source?index={i}")).json() for i in (0, 2)]
            assert revised["version"] == 2 and revised["prompt"] != base["prompt"]
            assert revised["sha256"] == base["sha256"]
            wrong = await c.post(path+"submit", json=body(second, 42))
            assert wrong.status_code == 409 and jobs.list(pid) == before
            request = dict(body(second, 42), source=2)
            result = (await c.post(path+"submit", json=request)).json()
            assert result["configuration"] == second and result["created"]
            assert not (await c.post(path+"submit", json=request)).json()["created"]
            actual = jobs.read(pid, result["run"])["run"]["request"]
            assert actual["brief"]["version"] == 2 and actual["prompt"]["positive"] == revised["prompt"]
            assert flow.configs.load(pid, keys[0])["request"]["brief"]["version"] == 1
            aid = flow.configs.load(pid, second)["reference"]["view"]["asset_id"]
            flow.archive.revoke(pid, aid)
            assert (await c.get(path+"sources?menu=true")).json() == [menu[2]]
            for i in (0, 2):
                assert (await c.get(path+f"source?index={i}")).status_code == 409
                assert (await c.get(path+f"image?index={i}")).status_code == 409
            assert (await c.post(path+"submit", json=request)).status_code == 409
            other = (await c.get(path+"source?index=1")).json()
            assert other["configuration"] == keys[1]
            assert (await c.post(path+"submit", json=dict(body(keys[1], 42), source=1))).json()["created"]
            # 全部失效时不返回空菜单或退回默认视图。
            flow.archive.revoke(pid, flow.configs.load(pid, keys[1])["reference"]["view"]["asset_id"])
            assert (await c.get(path+"sources?menu=true")).status_code == 409

    asyncio.run(check())


def test_unavailable_view_group(tmp_path, monkeypatch):
    flow, pid, keys, second = setup_project(tmp_path)
    options = [(keys[0], second)]
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], also_configurations=options)
    load = flow.configs.load
    issue = "AUTH_DENIED"

    def check_load(p, k):
        if k == second:
            raise ProjectError(issue)
        return load(p, k)

    monkeypatch.setattr(flow.configs, "load", check_load)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        studio(flow, pid, keys, 8731, "local", also_configurations=options)

    async def check():
        nonlocal issue
        async with client(app) as c:
            c.headers.update(AUTH)
            path = "/api/studio/sources?menu=true"
            assert (await c.get(path)).json() == [dict(view=1, index=1, version=1, configuration=keys[1])]
            for issue in ("VERSION_STALE", "DIGEST_MISMATCH", "PROJECT_ARCHIVED"):
                assert (await c.get(path)).status_code == 409

    asyncio.run(check())


@pytest.mark.parametrize("when", [0, 1, 2, 3])
def test_revoke_during_menu_is_not_a_partial_success(tmp_path, monkeypatch, when):
    flow, pid, keys, second = setup_project(tmp_path)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], also_configurations=[(keys[0], second)])
    load = flow.configs.load
    asset = load(pid, keys[1])["reference"]["view"]["asset_id"]
    calls = 0

    def invalidate(p, k):
        nonlocal calls
        config = load(p, k)
        if calls == when:
            flow.archive.revoke(pid, asset)
        calls += 1
        return config

    monkeypatch.setattr(flow.configs, "load", invalidate)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            path = "/api/studio/sources?menu=true"
            first = await c.get(path)
            assert first.status_code == 409 and not first.content
            recovered = (await c.get(path)).json()
            assert [r["index"] for r in recovered] == [0, 2]
            assert [r["configuration"] for r in recovered] == [keys[0], second]

    asyncio.run(check())


def test_only_explicit_matching_configurations(tmp_path):
    flow, pid, keys, second = setup_project(tmp_path)
    req = flow.configs.load(pid, second)["request"]
    vid = req["source_view_id"]
    wrong_seed = flow.configure(pid, req["brief"]["design_brief_id"], 2, vid, 9)
    bid = flow.templates.save(pid, FIELDS)["brief"]["design_brief_id"]
    separate = flow.configure(pid, bid, 1, vid, 42)
    base = keys[0]
    valid = (base, second)
    for extra in ([(base, separate)], [(base, keys[1])], [(base, wrong_seed)], [(keys[1], second)],
                  [(second, base)], [valid, valid], [(base, base)], [(base, "a"*64)]):
        with pytest.raises(ProjectError):
            studio(flow, pid, keys, 8731, "local", also_configurations=extra)
    assert Jobs(flow.archive.ws).list(pid) == []


def test_cli_rejects_unknown_record_and_implicit_versions(tmp_path, monkeypatch):
    import uvicorn

    flow, pid, keys, second = setup_project(tmp_path/"isolated")
    item, _ = flow.submit(pid, keys[0], "primary")
    data = dict(record=item, configuration=keys[0])
    (tmp_path/"entry.json").write_text(json.dumps(data), encoding="utf8")
    started = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: started.append(app))
    argv = ["studio", str(tmp_path), "entry.json", "--allow-simulated-write"]
    for flag, record in [("--also", "entry.json"), ("--also-configuration", "other.json")]:
        monkeypatch.setattr(sys, "argv", argv + [flag, record, second])
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 2 and not started
    monkeypatch.setattr(sys, "argv", argv + ["--also-configuration", "entry.json", second])
    main()
    assert len(started) == 1


if __name__ == "__main__":
    from packages.A.R17b.check_browser import serve
    for host in ("RH", "SU"):
        with tempfile.TemporaryDirectory() as folder:
            flow, pid, keys, second = setup_project(Path(folder), host)
            try:
                flow.archive.ws.store.migrate(extensions=MIGRATIONS)
                serve([], "templates_check.mjs", factory=lambda port, token: studio(
                    flow, pid, keys, port, token, allow_version_save=True,
                    also_configurations=[(keys[0], second)]))

                def after_revoke(port, token):
                    app = studio(flow, pid, keys, port, token, allow_version_save=True,
                                 also_configurations=[(keys[0], second)])
                    flow.archive.revoke(pid, flow.configs.load(pid, keys[0])["reference"]["view"]["asset_id"])
                    return app

                serve([], "remaining_check.mjs", factory=after_revoke)
            finally:
                flow.archive.ws.store.engine.dispose()


def test_source_window_menu_expiry(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from packages.A.R16c import archive

    flow, pid, keys, second = setup_project(tmp_path)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], also_configurations=[(keys[0], second)])
    original = flow.configs.load
    asset = original(pid, keys[1])["reference"]["view"]["asset_id"]
    with flow.archive.ws.store.engine.begin() as db:
        changed = db.exec_driver_sql(
            "UPDATE assets SET record=json_set(record,'$.rights.expires_at',?) "
            "WHERE project_id=? AND asset_id=?", ("2030-01-01T00:00:00Z", pid, asset))
        assert changed.rowcount == 1

    class Expired(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2030, 1, 1, tzinfo=timezone.utc).astimezone(tz)

    def after_load(p, k):
        config = original(p, k)
        if k == second:
            monkeypatch.setattr(archive, "datetime", Expired)
        return config

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            path = "/api/studio/sources?menu=true"
            assert len((await c.get(path)).json()) == 3
            monkeypatch.setattr(flow.configs, "load", after_load)
            response = await c.get(path)
            assert response.status_code == 409 and not response.content
            assert [r["index"] for r in (await c.get(path)).json()] == [0, 2]
    asyncio.run(check())

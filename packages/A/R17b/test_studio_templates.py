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
            assert (await c.get(path+"sources?menu=true")).status_code == 409
            assert (await c.post(path+"submit", json=request)).status_code == 409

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
            finally:
                flow.archive.ws.store.engine.dispose()

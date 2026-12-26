"""仅在自造、相互独立的两个库中核对工作台入口。"""
import asyncio
import json
from pathlib import Path
import sys

import httpx
import pytest

from packages.A.R04c.test_workflow import project, ready
from packages.A.R16b.projects import ProjectError
from packages.A.R16b import demo
from packages.A.R16e.jobs import Jobs


def fixture(folder, name="RH-P", pair=None):
    flow, pid = pair or project(folder / "isolated")
    view, _, key = ready(flow, pid, name)
    info, _ = flow.submit(pid, key, "start-" + name)
    result = flow.execute(pid, key, info["run"]["run_id"], 1)
    path = folder / (name + ".json")
    path.write_text(json.dumps(dict(configuration=key, record=result)), encoding="utf-8")
    return flow, pid, view, key, path


@pytest.mark.parametrize("opts", [
    ["--studio-record", "a.json"], ["--workbench", "--allow-version-save"], ["--allow-simulated-write"],
    ["--studio-record", "a.json", "--allow-simulated-write"],
    ["--workbench", "--studio-record", "a.json"],
    ["--workbench", "--allow-simulated-write"],
    ["--workbench", "--studio-record", "a.json", "--allow-sim"],
])
def test_explicit_selection(tmp_path, opts, monkeypatch):
    root = tmp_path / "not-created"
    monkeypatch.setattr(sys, "argv", ["demo", str(root), *opts])
    with pytest.raises(SystemExit) as error:
        demo.main()
    assert error.value.code == 2 and not root.exists()


def test_isolation_and_retry_boundary(tmp_path):
    from packages.A.R16b.studio_entry import combined
    src, root = tmp_path / "images", tmp_path / "work"
    flow, pid, view, key, path = fixture(src)
    _, _, _, other, _ = fixture(src, "SU-O", (flow, pid))
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("demo-ui", encoding="utf-8")
    token = "for-one-launch"
    app = combined(root, [path], ui, token)
    origin = "http://127.0.0.1:8789"
    headers = {"Origin": origin, "X-Preview": token}

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as c:
            assert (await c.get("/projects/")).text == "demo-ui"
            assert (await c.get("/api/projects")).json() == []
            assert (await c.get("/api/projects/" + pid)).status_code == 404
            assert (await c.get("/api/studio/sources")).status_code == 403
            for url in ("/studio", "/", "/studio.js", "/preview.js", "/studio.css", "/preview.css"):
                response = await c.get(url)
                assert response.status_code == 200 and token not in response.text
                assert response.headers["Cache-Control"] == "no-store"
                assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
            project_row = (await c.post("/api/projects", json={"name": "主库项目"})).json()
            work = "/api/projects/" + project_row["project_id"] + "/work"
            c.headers.update(headers)
            assert (await c.get("/api/studio/sources")).json() == 1
            assert (await c.get("/api/studio/source?index=1")).status_code == 409
            assert (await c.get("/api/studio/image?index=0")).status_code == 200
            submit = "/api/studio/submit"
            opts = dict(source=0, configuration=key, seed=8765, confirmed=True)
            for bad in ({"Origin": "http://localhost:8789"}, {"X-Preview": "old"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Host": "127.0.0.1:8711"}):
                assert (await c.post(submit, json=opts, headers=bad)).status_code == 403
            assert (await c.post(submit, json={**opts, "configuration": other})).status_code == 409
            assert (await c.post(submit, json={**opts, "confirmed": False})).status_code == 409
            assert len(Jobs(flow.archive.ws).list(pid)) == 2
            first = (await c.post(submit, json=opts)).json()
            assert first["simulated"] and first["created"] and first["status"] == "succeeded"
            again = (await c.post(submit, json=opts)).json()
            assert not again["created"] and again["run"] == first["run"]
            assert (await c.get("/api/0/1/output")).status_code == 200
            assert (await c.post("/api/0/1/retry")).status_code == 409
            current = (await c.get(work)).json()
            assert not current["assets"] and not current["jobs"]
            assert len(Jobs(flow.archive.ws).list(pid)) == 3
            flow.archive.revoke(pid, view["asset_id"])
            assert (await c.get("/api/0/1/output")).status_code == 409
            assert (await c.post(submit, json=opts)).status_code == 409

    asyncio.run(check())


@pytest.mark.parametrize("bad", ["same", "nested", "ancestor", "link", "relative", "wrong", "other",
                                 "empty", "hardlink", "revoked", "broken", "duplicate", "another_pid"])
def test_fail_before_workbench_write(tmp_path, bad):
    from packages.A.R16b.studio_entry import combined
    src, root = tmp_path / "images", tmp_path / "work"
    flow, pid, view, key, path = fixture(src)
    data = json.loads(path.read_bytes())
    paths = [path]
    if bad == "same":
        root = src / "isolated"
    if bad == "nested":
        root = src / "sub"
    if bad == "ancestor":
        root = tmp_path
    if bad == "link":
        paths = [src / ".." / src.name / path.name]
    if bad == "relative":
        paths = [Path(path.name)]
    if bad == "wrong":
        data["configuration"] = "f" * 64
        path.write_text(json.dumps(data), encoding="utf-8")
    if bad == "other":
        paths.append(fixture(tmp_path / "second")[4])
    if bad == "empty":
        paths = []
    if bad == "hardlink":
        (src / "alias").hardlink_to(path)
    if bad == "revoked":
        flow.archive.revoke(pid, view["asset_id"])
    if bad == "broken":
        path.write_bytes(b"[]")
    if bad == "duplicate":
        paths *= 2
    if bad == "another_pid":
        new = flow.archive.ws.create("另一项目")["project_id"]
        paths.append(fixture(src, "SU-O", (flow, new))[4])
    db = src / "isolated" / "archflow.db"
    before = db.read_bytes()
    with pytest.raises(ProjectError):
        combined(root, paths, tmp_path, "token")
    assert before == db.read_bytes()
    if root != db.parent:
        assert not (root / "archflow.db").exists()


def test_version_opt_in_requires_prepared_database(tmp_path):
    from packages.A.R16b.studio_entry import combined
    from packages.A.R08a.history import MIGRATIONS
    src, root = tmp_path / "images", tmp_path / "work"
    flow, pid, _, key, path = fixture(src)
    ui = tmp_path / "ui"
    ui.mkdir()
    with pytest.raises(ProjectError, match="VERSION_TABLE_MISSING"):
        combined(root, [path], ui, "token", allow_version_save=True)
    assert not root.exists()
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)
    origin = "http://127.0.0.1:8789"

    async def run(allow):
        app = combined(root, [path], ui, "token", allow_version_save=allow)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin,
                                    headers={"Origin": origin, "X-Preview": "token"}) as client:
            row = (await client.post("/api/studio/submit", json=dict(
                source=0, configuration=key, seed=12, confirmed=True))).json()
            assert row.get("can_save", False) is allow
            saved = await client.post("/api/studio/save", json=dict(
                slot=row["slot"], configuration=row["configuration"], run=row["run"],
                attempt=1, parent=None, decision="revise", reason="测试", comment="仅为模拟", confirmed=True))
            if allow:
                data = saved.json()
                assert data["project"] == pid and data["simulated"]
                assert (await client.get(f"/api/{data['slot']}")).json()["version"] == data["version"]
            else:
                assert saved.status_code in (404, 405)
    asyncio.run(run(False))
    asyncio.run(run(True))



def test_mistaken_studio_as_workbench(tmp_path, monkeypatch, capsys):
    # 两套独立的校样库。模拟前端构建，实际进入迁移检查。
    other = tmp_path / "other" / "isolated"
    flow, _ = project(other)
    flow.archive.ws.store.engine.dispose()
    chosen, _, _, _, record = fixture(tmp_path / "pick")
    chosen.archive.ws.store.engine.dispose()
    libraries = [other / "archflow.db", record.parent / "isolated" / "archflow.db"]
    before = [f.read_bytes() for f in libraries]
    (tmp_path / "engineering/ci/node_modules").mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "runtime"))
    monkeypatch.setattr(demo.subprocess, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(demo.uvicorn, "run", lambda *a, **k: pytest.fail("不得启动"))
    monkeypatch.setattr(sys, "argv", ["demo", str(other), "--workbench", "--studio-record",
                                      str(record), "--allow-simulated-write"])
    with pytest.raises(SystemExit) as err:
        demo.main()
    captured = capsys.readouterr()
    assert err.value.code == 2 and "迁移版本" in captured.err
    assert str(tmp_path) not in captured.err and "Traceback" not in captured.err
    assert "http://" not in captured.out
    assert [f.read_bytes() for f in libraries] == before



@pytest.mark.parametrize("options", [[], ["--workbench"], ["--workbench", "--studio-record", "a.json",
                                                           "--allow-simulated-write"]])
def test_resume_needs_explicit_save_and_record(tmp_path, monkeypatch, options, capsys):
    root = tmp_path / "unused"
    monkeypatch.setattr(sys, "argv", ["demo", str(root), *options, "--resume-parent", "a.json", "0" * 64])
    with pytest.raises(SystemExit) as error:
        demo.main()
    assert error.value.code == 2 and not root.exists()
    assert "接续父版" in capsys.readouterr().err


def test_resume_verified_before_main_and_bound_to_selected_record(tmp_path):
    from packages.A.R16b.studio_entry import combined
    from packages.A.R08a.history import History, MIGRATIONS

    folder, root = tmp_path / "images", tmp_path / "work"
    flow, pid, _, key, path = fixture(folder)
    second = fixture(folder, "RH-O", (flow, pid))[4]
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)
    history = History(flow)
    run = json.loads(path.read_text(encoding="utf-8"))["record"]["run"]["run_id"]
    base = history.save(pid, key, run, decision="keep", reason="保存原构图", comment="仅校样")
    before = Jobs(flow.archive.ws).list(pid)
    for record, version in [("wrong.json", base), (str(path), base), ("../" + path.name, base),
                            (second.name, base), (path.name, "a" * 64)]:
        with pytest.raises(ProjectError):
            combined(root, [path, second], tmp_path, "token", allow_version_save=True,
                     resume_parents=[(record, version)])
        assert not root.exists()
    app = combined(root, [second, path], tmp_path, "token", allow_version_save=True,
                   resume_parents=[(path.name, base)])
    origin = "http://127.0.0.1:8789"

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
            endpoint = "/api/studio/source?index="
            assert (await client.get(endpoint + "1")).status_code == 403
            client.headers.update({"Origin": origin, "X-Preview": "token"})
            assert "parents" not in (await client.get(endpoint + "0")).json()
            parents = (await client.get(endpoint + "1")).json()["parents"]
            assert parents == [{"version": base, "seed": 42}]
            assert (await client.get("/api/projects")).json() == []
            assert Jobs(flow.archive.ws).list(pid) == before
            row = (await client.post("/api/studio/submit", json=dict(
                source=1, configuration=key, seed=17, confirmed=True))).json()
            data = dict(slot=row["slot"], configuration=row["configuration"], run=row["run"],
                        attempt=1, parent=base, decision="revise", reason="构图", comment="复核", confirmed=True)
            saved = (await client.post("/api/studio/save", json=data)).json()
            assert saved["project"] == pid and saved["simulated"]
            assert history.trace(pid, saved["version"])[-1]["parent"] == base
            assert (await client.get("/api/projects")).json() == []
    asyncio.run(check())

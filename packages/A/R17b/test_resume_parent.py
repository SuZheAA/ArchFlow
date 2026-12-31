"""重启时仅恢复本机操作者点名的同源父版。"""
import asyncio

import pytest

from packages.A.R04c.test_workflow import ready
from packages.A.R08a.history import History, MIGRATIONS
from packages.A.R16b.projects import ProjectError
from packages.A.R16e.jobs import Jobs
from packages.A.R17b.studio import studio
from packages.A.R17b.test_studio import AUTH, body, case, client
from packages.A.R17b.test_studio_versions import decision, enabled, SAVE, SUBMIT

SOURCE = "/api/studio/source?index="


def initial(root, kind="RH-P"):
    flow, pid, _, key, _ = case(root, kind)
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)

    async def create():
        async with client(enabled(flow, pid, key)) as c:
            c.headers.update(AUTH)
            row = (await c.post(SUBMIT, json=body(key, 0))).json()
            first = (await c.post(SAVE, json=decision(row))).json()["version"]
            data = decision(row, parent=first, decision="revise")
            second = (await c.post(SAVE, json=data)).json()["version"]
            return first, second

    return flow, pid, key, *asyncio.run(create())


def resumed(flow, pid, keys, pairs, allow=True):
    return studio(flow, pid, keys, 8731, AUTH["X-Preview"], allow_version_save=allow, resume_parents=pairs)


@pytest.mark.parametrize("kind", ["RH-P", "SU-P"])
def test_resume_exact_selection(tmp_path, kind):
    flow, pid, key, first, second = initial(tmp_path, kind)
    other = ready(flow, pid, kind[:3] + "O")[2]
    history = History(flow)
    before = history.tree(pid)
    jobs = Jobs(flow.archive.ws).list(pid)
    app = resumed(flow, pid, [key, other], [(key, second)])

    async def check():
        async with client(app) as c:
            assert (await c.get(SOURCE + "0")).status_code == 403
            c.headers.update(AUTH)
            assert "parents" not in (await c.get(SOURCE + "1")).json()
            info = await c.get(SOURCE + "0")
            assert info.json()["parents"] == [{"version": second, "seed": 0}]
            assert first not in info.text and "仅模拟回放" not in info.text
            assert (await c.get("/api/0")).status_code != 200
            assert history.tree(pid) == before and Jobs(flow.archive.ws).list(pid) == jobs
            foreign = (await c.post(SUBMIT, json=dict(body(other), source=1))).json()
            assert (await c.post(SAVE, json=decision(foreign, parent=second))).status_code == 409
            row = (await c.post(SUBMIT, json=body(key, 2**32-1))).json()
            assert (await c.post(SAVE, json=decision(row, parent=first))).status_code == 409
            selected = decision(row, parent=second)
            result = (await c.post(SAVE, json=selected)).json()
            assert (await c.post(SAVE, json=selected)).json() == result
            path = history.trace(pid, result["version"])
            assert [n["version_id"] for n in path] == [first, second, result["version"]]
            assert len(history.tree(pid)) == 3
            flow.archive.revoke(pid, path[0]["candidate"]["asset_id"])
            assert (await c.get(SOURCE + "0")).status_code != 200
            assert (await c.post(SAVE, json=selected)).status_code != 200
            assert (await c.get(SOURCE + "1")).status_code == 200

    asyncio.run(check())


def test_resume_rejects_other_view_missing_version_and_duplicate(tmp_path):
    flow, pid, key, first, second = initial(tmp_path)
    other = ready(flow, pid, "RH-O")[2]
    for keys, pairs, allow in [
        ([key], [(key, first)], False),
        ([key], [(other, first)], True),
        ([other], [(other, second)], True),
        ([key], [(key, "f" * 64)], True),
        ([key], [(key, first), (key, first)], True),
    ]:
        with pytest.raises(ProjectError):
            resumed(flow, pid, keys, pairs, allow)
    assert len(History(flow).tree(pid)) == 2


def test_same_leaf_cannot_import_mixed_ancestry(tmp_path):
    flow, pid, key, first, _ = initial(tmp_path)
    other = ready(flow, pid, "RH-O")[2]
    h = History(flow)
    row, _ = flow.submit(pid, other, "mixed")
    rid = row["run"]["run_id"]
    flow.execute(pid, other, rid, 1)
    mixed = h.save(pid, other, rid, parent=first, reason="其他视角", comment="校验", decision="keep")
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
        resumed(flow, pid, [key, other], [(other, mixed)])



def test_resume_cli_requires_selected_record(tmp_path, monkeypatch, capsys):
    import json
    import sys
    import uvicorn
    from packages.A.R17b.studio import main

    flow, pid, key, _, second = initial(tmp_path / "isolated")
    item, _ = flow.submit(pid, key, "source-record")
    result = flow.execute(pid, key, item["run"]["run_id"], 1)
    (tmp_path / "chosen.json").write_text(json.dumps(dict(configuration=key, record=result)), encoding="utf-8")
    apps = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: apps.append(app))
    basic = ["studio", str(tmp_path), "chosen.json", "--allow-simulated-write"]
    for extra in [["--resume-parent", "chosen.json", second],
                  ["--allow-version-save", "--resume-parent", "wrong.json", second],
                  ["--allow-version-save", "--resume-parent", "chosen.json", "a" * 64]]:
        monkeypatch.setattr(sys, "argv", basic + extra)
        with pytest.raises(SystemExit) as exc:
            main()
        captured = capsys.readouterr()
        assert exc.value.code == 2 and not captured.out and not apps
        assert "Traceback" not in captured.err and str(tmp_path) not in captured.err
    monkeypatch.setattr(sys, "argv", basic + ["--allow-version-save", "--resume-parent", "chosen.json", second])
    main()
    assert len(apps) == 1
    token = capsys.readouterr().out.strip().split("#")[-1]

    async def check():
        async with client(apps[0]) as c:
            c.headers.update(dict(AUTH, **{"X-Preview": token}))
            assert (await c.get(SOURCE + "0")).json()["parents"] == [{"version": second, "seed": 0}]
    asyncio.run(check())


@pytest.mark.parametrize("condition", ["revoked", "expired"])
def test_source_window_parent(tmp_path, monkeypatch, condition):
    from datetime import datetime, timezone
    from packages.A.R16c import archive
    from packages.A.R17b import studio_versions

    # 测试库的输出登记和任务快照需在同一事务中使用相同的有效期。
    if condition == "expired":
        from packages.A.R04c.workflow import _BoundJobs
        store = _BoundJobs._store_output

        def expiring(self, db, run, png):
            output, result = store(self, db, run, png)
            end = "2030-01-01T00:00:00Z"
            output["rights"]["expires_at"] = end
            changed = db.exec_driver_sql(
                "UPDATE assets SET record=json_set(record,'$.rights.expires_at',?) "
                "WHERE project_id=? AND asset_id=?", (end, run["project_id"], output["asset_id"]))
            assert changed.rowcount == 1
            return output, result
        monkeypatch.setattr(_BoundJobs, "_store_output", expiring)

    flow, pid, key, _, last = initial(tmp_path)
    other = ready(flow, pid, "RH-O")[2]
    app = resumed(flow, pid, [key, other], [(key, last)])
    asset = History(flow).trace(pid, last)[0]["candidate"]["asset_id"]
    if condition == "expired":
        assert flow.archive.read(pid, asset)[0]["rights"]["expires_at"] == "2030-01-01T00:00:00Z"
    original = studio_versions.Version.restore
    done = []

    class Expired(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2030, 1, 1, tzinfo=timezone.utc).astimezone(tz)

    def after_restore(self):
        result = original(self)
        if not done:
            if condition == "expired":
                monkeypatch.setattr(archive, "datetime", Expired)
            else:
                flow.archive.revoke(pid, asset)
            done.append(True)
        return result

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            assert (await c.get(SOURCE+"0")).json()["parents"][0]["version"] == last
            monkeypatch.setattr(studio_versions.Version, "restore", after_restore)
            response = await c.get(SOURCE+"0")
            assert done == [True] and response.status_code == 409 and not response.content
            assert (await c.get(SOURCE+"0")).status_code == 409
            assert (await c.get(SOURCE+"1")).status_code == 200
    asyncio.run(check())


def test_recheck_parent_config_during_later_choice(tmp_path, monkeypatch):
    from packages.A.R17b.studio_versions import Version

    flow, pid, key, first, _ = initial(tmp_path)
    ws = flow.archive.ws
    original = Version.restore

    async def check():
        async with client(enabled(flow, pid, key)) as c:
            c.headers.update(AUTH)
            item = (await c.post(SUBMIT, json=body(key, 57))).json()
            earlier = (await c.post(SAVE, json=decision(item))).json()["version"]

        path = ws.scope(pid, "tasks") / (item["configuration"] + ".json")
        data = path.read_bytes()
        changed = []

        def during_second(view):
            if view.version == first and not changed:
                path.write_bytes(data[:-1] + b" ")
                changed.append(True)
            return original(view)

        app = resumed(flow, pid, [key], [(key, earlier), (key, first)])
        async with client(app) as c:
            c.headers.update(AUTH)
            url = SOURCE + "0"
            expected = (await c.get(url)).json()
            assert [p["seed"] for p in expected["parents"]] == [57, 0]
            try:
                with monkeypatch.context() as m:
                    m.setattr(Version, "restore", during_second)
                    reply = await c.get(url)
                assert changed == [True]
                assert reply.status_code == 409 and not reply.content
            finally:
                path.write_bytes(data)
            assert (await c.get(url)).json() == expected

    try:
        asyncio.run(check())
    finally:
        ws.store.engine.dispose()

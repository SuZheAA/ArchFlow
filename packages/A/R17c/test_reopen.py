import asyncio
import sys
from copy import deepcopy

import httpx
import pytest

from packages.A.R04c import workflow as w
from packages.A.R08a.test_iterations import start, run, save
from packages.A.R16b.projects import Projects, ProjectError
from packages.A.R17b.preview import application
from packages.A.R17c.reopen import Version, main


def prepared(root):
    history, pid = start(root)
    base = run(history, pid)
    first = save(history, pid, base)
    child = run(history, pid, 17, base[2])
    last = save(history, pid, child, first)
    return history, pid, first, last


def expiring_ancestor(root, monkeypatch):
    """The parent uses a different view. Only its normalized file expires."""
    from datetime import datetime, timezone
    from packages.A.R16c import archive

    history, pid = start(root)
    base = run(history, pid)
    parent = save(history, pid, base)
    child = run(history, pid, 17)
    last = save(history, pid, child, parent)
    standalone = save(history, pid, child)
    aid = base[2][0]["normalization"]["asset_id"]
    assert aid != child[2][0]["normalization"]["asset_id"]
    with history.ws.store.engine.begin() as db:
        updated = db.exec_driver_sql(
            "UPDATE assets SET record=json_set(record,'$.rights.expires_at',?) "
            "WHERE project_id=? AND asset_id=?", ("2030-01-01T00:00:00Z", pid, aid))
        assert updated.rowcount == 1

    class Clock(datetime):
        instant = datetime(2029, 12, 31, 23, 59, 59, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(archive, "datetime", Clock)
    flow = w.Workflow(Projects(root, read_only=True).for_owner("local"))
    panel = Version(flow, pid, last)

    def advance():
        Clock.instant = datetime(2030, 1, 1, tzinfo=timezone.utc)

    return panel, advance, Version(flow, pid, standalone)


def test_ancestor_expiry_after_trace(tmp_path, monkeypatch):
    panel, advance, _ = expiring_ancestor(tmp_path, monkeypatch)
    assert panel.restore()["version"] == panel.version
    restore = panel._restore

    def after_images():
        bundle = restore()
        advance()
        return bundle

    monkeypatch.setattr(panel, "_restore", after_images)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        panel.restore()


@pytest.mark.parametrize("route", ["/api/0", "/api/0/1/original", "/api/0/1/output"])
def test_ancestor_expiry_during_preview(tmp_path, monkeypatch, route):
    from packages.A.R17b.preview import Preview

    panel, advance, _ = expiring_ancestor(tmp_path, monkeypatch)
    read = Preview.read
    completed = []

    def after_preview(self, *args):
        result = read(self, *args)
        completed.append(True)
        advance()
        return result

    monkeypatch.setattr(Preview, "read", after_preview)

    async def check():
        app = application([panel], 8717, "test-only")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://127.0.0.1:8717") as client:
            response = await client.get(route, headers={"X-Preview": "test-only"})
            assert completed == [True]
            assert response.status_code == 409 and not response.content
            assert response.headers["cache-control"] == "no-store"

    asyncio.run(check())


@pytest.mark.parametrize("channel", ["pair", "cli"])
def test_ancestor_expiry_after_batch_recheck(tmp_path, monkeypatch, channel, capsys):
    from packages.A.R17c import reopen

    right, advance, left = expiring_ancestor(tmp_path, monkeypatch)
    recheck = reopen._recheck
    calls = []

    def after_batch(*args):
        recheck(*args)
        calls.append(True)
        advance()

    monkeypatch.setattr(reopen, "_recheck", after_batch)
    if channel == "pair":
        with pytest.raises(ProjectError, match="AUTH_DENIED"):
            left.compare(right)
    else:
        monkeypatch.setattr(sys, "argv", ["reopen", str(tmp_path), left.pid, left.version, right.version])
        with pytest.raises(SystemExit) as exc:
            main()
        out = capsys.readouterr()
        assert exc.value.code == 2 and not out.out and "AUTH_DENIED" in out.err
        assert left.version not in out.err and right.version not in out.err
    assert calls == [True]


def test_change_during_final_permission_check(tmp_path, monkeypatch):
    from packages.A.R17c import reopen

    h, pid, _, last = prepared(tmp_path)
    aid = h.trace(pid, last)[0]["candidate"]["asset_id"]
    original = reopen.check_rights
    changed = []

    def commit_after_read(permission):
        original(permission)
        if not changed:
            h.flow.archive.revoke(pid, aid)
            changed.append(True)

    monkeypatch.setattr(reopen, "check_rights", commit_after_read)
    with pytest.raises(ProjectError, match="VERSION_STALE"):
        Version(h.flow, pid, last).restore()
    assert changed == [True]


def test_reopen_after_restart_including_archive(tmp_path, monkeypatch):
    history, pid, first, last = prepared(tmp_path)
    expected = Version(history.flow, pid, last).restore()
    for name in ("submit", "retry", "execute", "configure"):
        monkeypatch.setattr(w.Workflow, name, lambda *a, **k: pytest.fail("不能重新生成"))
    monkeypatch.setattr(w, "simulate", lambda *a: pytest.fail("不能调用推理"))
    ws = Projects(tmp_path).for_owner("local")
    flow = w.Workflow(ws)
    version = Version(flow, pid, last)
    assert version.restore() == expected
    assert expected["request"]["settings"][0]["value"] == 17
    assert expected["template"]["prompt"] == expected["request"]["prompt"]
    assert expected["images"]["original"] == Version(flow, pid, first).restore()["images"]["original"]
    assert expected["images"]["output"] != Version(flow, pid, first).restore()["images"]["output"]
    assert version.read(1, "output") == expected["images"]["output"]
    other = ws.create("其他")["project_id"]
    with pytest.raises(ProjectError):
        Version(flow, other, last).restore()
    with pytest.raises(ProjectError):
        Version(flow, pid, "no").restore()
    ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)
    assert version.restore() == expected and version.read()["archived"]
    assert not version.read()["retryable"]
    with pytest.raises(ProjectError):
        version.retry(1)


@pytest.mark.parametrize("part", ["original", "normalized", "output", "parent", "config", "template"])
def test_incomplete_never_returns_partial_images(tmp_path, part):
    h, pid, first, last = prepared(tmp_path)
    version = Version(h.flow, pid, last)
    data = version.restore()
    if part == "template":
        with h.ws.store.engine.begin() as db:
            db.exec_driver_sql("DELETE FROM templates WHERE project_id=?", (pid,))
    elif part == "config":
        (h.ws.scope(pid, "tasks") / (data["chain"][0]["candidate"]["configuration"]+".json")).unlink()
    else:
        aid = (data["chain"][0]["candidate"]["asset_id"] if part == "parent"
               else data["images"][part][0]["asset_id"])
        (h.ws.scope(pid, "files") / aid).write_bytes(b"broken")
    with pytest.raises(ProjectError):
        version.restore()
    with pytest.raises(ProjectError):
        version.read(1, "original")


def test_modified_snapshot_and_late_revocation(tmp_path, monkeypatch):
    h, pid, _, last = prepared(tmp_path)
    version = Version(h.flow, pid, last)
    load = h.flow.templates.load

    def wrong(*args):
        snap = deepcopy(load(*args))
        snap["prompt"]["positive"] += "changed"
        return snap

    with monkeypatch.context() as patch:
        patch.setattr(h.flow.templates, "load", wrong)
        with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
            version.restore()
    restore = version._restore

    def revoke():
        data = restore()
        h.flow.archive.revoke(pid, data["images"]["original"][0]["asset_id"])
        return data

    monkeypatch.setattr(version, "_restore", revoke)
    with pytest.raises(ProjectError, match="VERSION_STALE"):
        version.restore()
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        version.restore()


@pytest.mark.parametrize("read_only", [False, True])
def test_read_only_http(tmp_path, read_only):
    h, pid, first, last = prepared(tmp_path)
    flow = w.Workflow(Projects(tmp_path, read_only=True).for_owner("local")) if read_only else h.flow
    panel = Version(flow, pid, last)
    app = application([panel, Version(flow, pid, first)], 8717, "local-test")
    origin = "http://127.0.0.1:8717"

    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as client:
            assert (await client.get("/api/0")).status_code == 403
            client.headers.update({"X-Preview": "local-test", "Origin": origin})
            for slot, version, seed in [(0, last, 17), (1, first, 42), (0, last, 17)]:
                response = await client.get(f"/api/{slot}")
                assert response.headers["cache-control"] == "no-store"
                state = response.json()
                assert state["version"] == version and state["brief_version"] == 1
                assert state["decision"] == "keep"
                assert state["recorded_at"] == h.trace(pid, version)[-1].get("recorded_at")
                assert not {"comment", "reason", "parent"} & state.keys()
                assert state["model"] == {"model_id": "simulation-image", "revision": None}
                assert state["settings"] == [{"name": "seed", "value": seed, "source": "explicit"}]
                assert not state["retryable"]
                assert not {"prompt", "request", "template", "chain", "rights"} & state.keys()
            assert (await client.post("/api/0/1/retry")).status_code == 409
            result = await client.get("/api/0/1/output")
            assert result.status_code == 200 and result.content == panel.restore()["images"]["output"][1]
    asyncio.run(check())


@pytest.mark.parametrize("data", [b"", b"not a database" * 50])
def test_cli_rejects_unusable_database(tmp_path, monkeypatch, capsys, data):
    db = tmp_path / "archflow.db"
    db.write_bytes(data)
    monkeypatch.setattr(sys, "argv", ["reopen", str(tmp_path), "prj_" + "a"*24, "b"*64])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out and "无法访问项目库" in captured.err
    assert "Traceback" not in captured.err and str(tmp_path) not in captured.err
    assert db.read_bytes() == data


@pytest.mark.parametrize("change", ["revoke", "corrupt", "concurrent"])
def test_cli_multiple_versions_recheck_before_print(tmp_path, monkeypatch, capsys, change):
    # 各版单独读取成功后发生变更，不得打印任何一版。
    h, pid, first, child = prepared(tmp_path)
    original = Version.restore
    calls = []

    def change_after_last(panel):
        bundle = original(panel)
        calls.append(panel.version)
        if panel.version == child:
            asset = bundle["chain"][0]["candidate"]["asset_id"]
            if change == "revoke":
                h.flow.archive.revoke(pid, asset)
            elif change == "corrupt":
                (h.ws.scope(pid, "files") / asset).write_bytes(b"changed")
            else:
                h.ws.update(pid, expected=h.ws.open(pid)["updated_at"], name="更新")
        return bundle

    monkeypatch.setattr(Version, "restore", change_after_last)
    monkeypatch.setattr(sys, "argv", ["reopen", str(tmp_path), pid, first, child])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2 and calls == [first, child]
    out = capsys.readouterr()
    assert not out.out and first not in out.err and child not in out.err
    if change == "concurrent":
        assert "写入结束后" in out.err and "原提示模板" not in out.err


def test_explicit_direct_parent_only(tmp_path, monkeypatch, capsys):
    import json

    h, pid = start(tmp_path)
    origin = run(h, pid)
    first = save(h, pid, origin)
    child = save(h, pid, run(h, pid, 17, origin[2]), first)
    other = save(h, pid, run(h, pid, 18, origin[2]), first)
    leaf = save(h, pid, run(h, pid, 0, origin[2]), child)
    monkeypatch.setattr(w, "simulate", lambda *_: pytest.fail("只读恢复不能发起生成"))
    argv = ["reopen", str(tmp_path), pid, leaf]
    monkeypatch.setattr(sys, "argv", argv)
    main()
    assert [r["version"] for r in json.loads(capsys.readouterr().out)] == [leaf]
    monkeypatch.setattr(sys, "argv", argv + ["--with-parent"])
    main()
    raw = capsys.readouterr().out
    rows = json.loads(raw)
    assert [r["version"] for r in rows] == [leaf, child]
    assert [r["settings"][0]["value"] for r in rows] == [0, 17]
    assert first not in raw and other not in raw
    assert all(not {"reason", "parent", "comment", "chain", "rights"} & r.keys() for r in rows)
    assert len(h.tree(pid)) == 4


@pytest.mark.parametrize("case", ["root", "multiple", "different", "revoke", "abbreviated"])
def test_parent_selection_fails_as_a_unit(tmp_path, monkeypatch, capsys, case):
    h, pid = start(tmp_path)
    origin = run(h, pid)
    first = save(h, pid, origin)
    child = save(h, pid, run(h, pid, 17, None if case == "different" else origin[2]), first)
    args = [first] if case == "root" else [child]
    if case == "multiple":
        # 两版各自都有合法的同视图父版，避免因首版没有父版而误通过。
        sibling = save(h, pid, run(h, pid, 18, origin[2]), first)
        args.append(sibling)
    if case == "revoke":
        h.flow.archive.revoke(pid, h.trace(pid, first)[0]["candidate"]["asset_id"])
    flag = "--with-p" if case == "abbreviated" else "--with-parent"
    monkeypatch.setattr(sys, "argv", ["reopen", str(tmp_path), pid, *args, flag])
    with pytest.raises(SystemExit) as exc:
        main()
    out = capsys.readouterr()
    assert exc.value.code == 2 and not out.out
    assert "Traceback" not in out.err and child not in out.err and first not in out.err
    if case == "multiple":
        assert "请只指定一个子版" in out.err and sibling not in out.err


@pytest.mark.parametrize("mode", ["cli", "compare"])
@pytest.mark.parametrize("position", [0, 1], ids=["ancestor", "selected"])
def test_change_earlier_configuration_during_other_read(tmp_path, monkeypatch, capsys, mode, position):
    h, pid, _, child = prepared(tmp_path)
    key = h.trace(pid, child)[position]["candidate"]["configuration"]
    later = save(h, pid, run(h, pid, 23))
    target = h.ws.scope(pid, "tasks") / (key + ".json")
    initial = target.read_bytes()
    original = Version._restore
    changed = []

    def during_second(panel):
        if panel.version == later and not changed:
            # 改动先读版本的配置副本，数据库和图片保持不变。
            target.write_bytes(initial[:-1] + b" ")
            changed.append(True)
        return original(panel)

    left, right = Version(h.flow, pid, child), Version(h.flow, pid, later)
    try:
        monkeypatch.setattr(Version, "_restore", during_second)
        if mode == "compare":
            with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
                left.compare(right)
        else:
            monkeypatch.setattr(sys, "argv", ["reopen", str(tmp_path), pid, child, later])
            with pytest.raises(SystemExit) as exc:
                main()
            assert exc.value.code == 2
            output = capsys.readouterr()
            assert not output.out and "DIGEST_MISMATCH" in output.err
            assert not any(x in output.err for x in (child, later, key, str(tmp_path)))
        assert changed == [True]
        target.write_bytes(initial)
        assert left.compare(right)["versions"] == [child, later]
    finally:
        h.ws.store.engine.dispose()


@pytest.mark.parametrize("mode", ["restore", "cli", "summary", "image"])
def test_configuration_changed_during_single_read(tmp_path, monkeypatch, capsys, mode):
    from packages.A.R17b.preview import Preview

    h, pid, _, child = prepared(tmp_path)
    preview = mode in ("summary", "image")
    key = h.trace(pid, child)[0 if preview else -1]["candidate"]["configuration"]
    target = h.ws.scope(pid, "tasks") / (key + ".json")
    initial = target.read_bytes()
    panel = Version(h.flow, pid, child)
    cls, method = (Preview, "read") if preview else (Version, "_restore")
    original = getattr(cls, method)

    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        target.write_bytes(initial[:-1] + b" ")
        return result

    try:
        with monkeypatch.context() as patch:
            patch.setattr(cls, method, change)
            if mode == "cli":
                patch.setattr(sys, "argv", ["reopen", str(tmp_path), pid, child])
                with pytest.raises(SystemExit) as exc:
                    main()
                out = capsys.readouterr()
                assert exc.value.code == 2 and not out.out and "DIGEST_MISMATCH" in out.err
                assert not any(value in out.err for value in (child, key, str(tmp_path)))
            else:
                with pytest.raises(ProjectError, match="^DIGEST_MISMATCH$"):
                    if preview:
                        panel.read(image="output" if mode == "image" else None)
                    else:
                        panel.restore()
        assert target.read_bytes() != initial
        target.write_bytes(initial)
        assert panel.read()["version"] == child
    finally:
        h.ws.store.engine.dispose()

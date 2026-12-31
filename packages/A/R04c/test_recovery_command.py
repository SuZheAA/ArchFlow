from concurrent.futures import ThreadPoolExecutor
import sqlite3
import sys

import pytest

from packages.A.R04c.recover import confirm, main
from packages.A.R04c.test_workflow import project, ready, w, ProjectError, Projects
from packages.A.R16e.jobs import Jobs


def test_interrupted_simulation_after_restart(tmp_path):
    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, "RH-P")
    _, _, wrong = ready(flow, pid, "SU-O")
    original = flow.submit(pid, key, "lost")[0]
    rid = original["run"]["run_id"]
    ws = Projects(tmp_path).for_owner("local")
    restarted = w.Workflow(ws)
    for config, number in [(wrong, 1), (key, 2), (key, True), (key, 0)]:
        with pytest.raises(ProjectError):
            confirm(restarted, pid, config, rid, number)
    assert Jobs(ws).read(pid, rid) == original

    def attempt(_):
        try:
            return confirm(restarted, pid, key, rid, 1)
        except ProjectError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, range(2))) == ["STATE_INCONSISTENT", "failed"]
    stopped = Jobs(ws).read(pid, rid)["run"]["attempts"][0]
    assert stopped["late_receipt_ids"] == []
    assert stopped["error"]["code"] == "INTERRUPTED"
    assert stopped["error"]["stage"] == "inference"
    assert stopped["error"]["retryable"] is True
    restarted.retry(pid, key, rid, 1)
    with pytest.raises(ProjectError):
        confirm(restarted, pid, key, rid, 1)
    restarted.execute(pid, key, rid, 2)
    saved = Jobs(ws).read(pid, rid)
    with pytest.raises(ProjectError):
        confirm(restarted, pid, key, rid, 2)
    assert Jobs(ws).read(pid, rid) == saved and saved["run"]["status"] == "succeeded"


def test_revoked_interruption_is_metadata_only(tmp_path, monkeypatch):
    flow, pid = project(tmp_path)
    view, _, key = ready(flow, pid, "RH-P")
    rid = flow.submit(pid, key, "lost")[0]["run"]["run_id"]
    flow.archive.revoke(pid, view["asset_id"])
    with monkeypatch.context() as m:
        m.setattr(flow.archive, "read", lambda *a: pytest.fail("不能读取图像"))
        assert confirm(flow, pid, key, rid, 1) == "failed"
    with pytest.raises(ProjectError):
        flow.retry(pid, key, rid, 1)
    ws = flow.archive.ws
    assert ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)["status"] == "archived"


def test_require_exact_confirmation(tmp_path, monkeypatch, capsys):
    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, "RH-P")
    pending = flow.submit(pid, key, "lost")[0]
    rid = pending["run"]["run_id"]
    argv = ["recover", str(tmp_path), pid, key, rid, "1"]
    monkeypatch.setattr(sys, "argv", argv + ["--confirmed"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    assert "--confirmed-stopped" in capsys.readouterr().err
    jobs = Jobs(flow.archive.ws)
    assert jobs.read(pid, rid) == pending
    monkeypatch.setattr(sys, "argv", argv + ["--confirmed-stopped"])
    main()
    assert capsys.readouterr().out.strip() == "failed"
    assert jobs.read(pid, rid)["run"]["attempts"][0]["error"]["code"] == "INTERRUPTED"


@pytest.mark.parametrize("data", [b"", b"private-invalid-db" * 40])
def test_unusable_database(tmp_path, monkeypatch, capsys, data):
    db = tmp_path / "archflow.db"
    db.write_bytes(data)
    monkeypatch.setattr(sys, "argv", ["recover", str(tmp_path), "prj_" + "a" * 24,
                                     "b" * 64, "run_" + "c" * 24, "1", "--confirmed-stopped"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "无法访问项目库" in err
    assert all(text not in err for text in ("Traceback", "SELECT", str(tmp_path), "private-invalid-db"))
    assert db.read_bytes() == data


def test_writer_lock_preserves_attempt(tmp_path, monkeypatch, capsys):
    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, "RH-P")
    pending = flow.submit(pid, key, "lost")[0]
    rid = pending["run"]["run_id"]
    monkeypatch.setattr(sys, "argv", ["recover", str(tmp_path), pid, key, rid, "1", "--confirmed-stopped"])
    db = sqlite3.connect(tmp_path / "archflow.db")
    try:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "无法访问项目库" in err and "Traceback" not in err and str(tmp_path) not in err
    finally:
        db.close()
    assert Jobs(flow.archive.ws).read(pid, rid) == pending


@pytest.mark.parametrize("close", ["recover", "execute"])
@pytest.mark.parametrize("case", ["RH-P", "SU-O"])
def test_changed_id_closes_only_the_old_attempt(tmp_path, monkeypatch, close, case):
    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, case)
    old = flow.submit(pid, key, "lost")[0]
    rid = old["run"]["run_id"]
    monkeypatch.setattr(w, "CID", "cap_replaced01")
    monkeypatch.setattr(w, "simulate", lambda *a: pytest.fail("不得重跑旧能力"))
    ws = Projects(tmp_path).for_owner("local")
    other = w.Workflow(ws)
    ledger = Jobs(ws)
    monkeypatch.setattr(other.archive, "read", lambda *a: pytest.fail("不得读取旧图"))
    with monkeypatch.context() as patch:
        incompatible = dict(w.capability(), model=dict(model_id="simulation-other", revision=None))
        patch.setattr(w, "capability", lambda: incompatible)
        with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
            if close == "recover":
                confirm(other, pid, key, rid, 1)
            else:
                other.execute(pid, key, rid, 1)
        assert ledger.read(pid, rid) == old
    if close == "recover":
        with pytest.raises(ProjectError):
            confirm(other, pid, key, rid, 2)
        assert ledger.read(pid, rid) == old
        assert confirm(other, pid, key, rid, 1) == "failed"
    else:
        with pytest.raises(ProjectError, match="REF_MISSING|VERSION_STALE|PARAMETER_INVALID"):
            other.execute(pid, key, rid, 1)
    saved = ledger.read(pid, rid)
    assert saved["run"]["status"] == "failed"
    assert saved["run"]["request"] == old["run"]["request"]
    assert saved["run"]["attempts"][0]["error"]["retryable"] is False
    assert saved["result"] is None and saved["output"] is None
    with pytest.raises(ProjectError):
        confirm(other, pid, key, rid, 1)
    with pytest.raises(ProjectError):
        other.retry(pid, key, rid, 1)
    assert ledger.read(pid, rid) == saved
    assert ws.update(pid, expected=ws.open(pid)["updated_at"], archive=True)["status"] == "archived"


@pytest.mark.parametrize("close", ["recover", "execute"])
@pytest.mark.parametrize("field", ["template", "adapter"])
@pytest.mark.parametrize("case", ["RH-O", "SU-P"])
def test_same_id_requires_original_metadata(tmp_path, monkeypatch, close, field, case):
    import rfc8785
    from packages.A.R02b.compiler import digest

    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, case)
    original = flow.submit(pid, key, "lost")[0]
    rid = original["run"]["run_id"]
    config = flow.configs.load(pid, key)
    if field == "template":
        config["template_sha256"] = "b" * 64
    else:
        config["capability"]["adapter"]["version"] = "9.8"
    other = digest(config)
    assert other != key and digest(config["request"]) == original["run"]["request_sha256"]
    ws = flow.archive.ws
    with (ws.scope(pid, "tasks") / (other + ".json")).open("xb") as out:
        out.write(rfc8785.dumps(config))

    with monkeypatch.context() as patch:
        patch.setattr(w, "simulate", lambda *args: pytest.fail("错误配置不得生成图像"))
        with pytest.raises(ProjectError, match="VERSION_STALE|SOURCE_MISMATCH"):
            if close == "recover":
                confirm(flow, pid, other, rid, 1)
            else:
                flow.execute(pid, other, rid, 1)
    assert Jobs(ws).read(pid, rid) == original
    assert confirm(flow, pid, key, rid, 1) == "failed"
    assert Jobs(ws).read(pid, rid)["run"]["attempts"][0]["error"]["code"] == "INTERRUPTED"

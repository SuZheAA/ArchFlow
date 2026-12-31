"""只在临时项目副本中测试原件对账，包含异常库和丢件。"""
import json
from pathlib import Path
import sys

import pytest

from packages.A.R16b.projects import Projects, ProjectError
from packages.A.R16c.test_archive import vault, picture
from packages.A.R16c.audit import inspect_originals, main


def invoke(path, pid, monkeypatch, capsys, code):
    monkeypatch.setattr(sys, "argv", ["audit", str(path), pid])
    if code == 0:
        main()
    else:
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == code
    stdout, stderr = capsys.readouterr()
    for text in (str(path), "敏感", "Traceback", "SELECT ", "ast_invalid"):
        assert text not in stdout + stderr
    if code == 2:
        assert not stdout and "备份" in stderr
        return None
    assert not stderr
    return json.loads(stdout)


def add(archive, pid):
    return archive.add(pid, picture(), "敏感.png", "敏感来源", "敏感授权")["asset_id"]


def replace(archive, pid, aid, value):
    with archive.ws.store.engine.begin() as db:
        db.exec_driver_sql("UPDATE assets SET record=? WHERE project_id=? AND asset_id=?",
                           (value, pid, aid))


def test_stopped_copy_and_archived_project(vault, tmp_path, monkeypatch, capsys):
    archive, pid = vault
    first = add(archive, pid)
    second = add(archive, pid)
    other = archive.ws.create("另一个项目")["project_id"]
    replace(archive, other, add(archive, other), "敏感记录")
    archive.ws.update(pid, expected=archive.ws.open(pid)["updated_at"], archive=True)
    db = tmp_path / "archflow.db"
    before = db.read_bytes()
    result = invoke(tmp_path, pid, monkeypatch, capsys, 0)
    assert result["verified_originals"] == 2 and result["issues"] == []
    assert first not in str(result) and second not in str(result)
    assert before == db.read_bytes()
    with pytest.raises(ProjectError):
        inspect_originals(archive.ws, pid)
    with pytest.raises(ProjectError, match="PROJECT_NOT_FOUND"):
        inspect_originals(Projects(tmp_path, read_only=True).for_owner("other"), pid)


def test_collect_multiple_issues_and_leave_orphans(vault, tmp_path, monkeypatch, capsys):
    archive, pid = vault
    folder = tmp_path / pid / "files"
    broken, missing, changed, linked, valid = [add(archive, pid) for _ in range(5)]
    replace(archive, pid, broken, "敏感记录")
    (folder / missing).rename(folder / "敏感备份")
    (folder / changed).write_bytes(b"x" * len(picture()))
    (tmp_path / "retained").hardlink_to(folder / linked)
    with archive.ws.store.engine.begin() as db:
        db.exec_driver_sql("INSERT INTO assets(project_id,asset_id,record) VALUES(?,?,?)", (pid, "ast_invalid", "敏感路径"))
    before = {p: p.read_bytes() for p in [*folder.iterdir(), tmp_path / "archflow.db"]}
    result = invoke(tmp_path, pid, monkeypatch, capsys, 1)
    assert result["verified_originals"] == 1 and result["unregistered_entries"] == 1
    assert valid not in str(result)
    assert {x["asset_id"]: x["code"] for x in result["issues"]} == {
        broken: "INVALID_RECORD", missing: "MISSING_FILE", changed: "DIGEST_MISMATCH",
        linked: "UNSAFE_FILE", None: "INVALID_RECORD"}
    assert all(p.read_bytes() == data for p, data in before.items())
    assert set(folder.iterdir()) == set(before) - {tmp_path / "archflow.db"}


@pytest.mark.parametrize("reason", ["expired", "revoked", "blank"])
def test_no_open_when_unauthorized(vault, tmp_path, monkeypatch, capsys, reason):
    archive, pid = vault
    aid = add(archive, pid)
    row = archive.list(pid)[0]
    if reason == "revoked":
        archive.revoke(pid, aid)
    else:
        if reason == "expired":
            row["rights"]["expires_at"] = "2000-01-01T00:00:00Z"
        else:
            row["rights"]["authorization_ref"] = "  "
        replace(archive, pid, aid, json.dumps(row))
    original = Path.open

    def guard(self, *args, **kwargs):
        if self.name == aid:
            pytest.fail("不得读取文件")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    result = invoke(tmp_path, pid, monkeypatch, capsys, 1)
    assert result["verified_originals"] == 0
    assert result["issues"] == [{"asset_id": aid, "code": "AUTH_DENIED"}]


def test_empty_and_missing_database(vault, tmp_path, monkeypatch, capsys):
    _, pid = vault
    assert not invoke(tmp_path, pid, monkeypatch, capsys, 1)["verified_originals"]
    assert not invoke(tmp_path / "missing", pid, monkeypatch, capsys, 2)
    assert not (tmp_path / "missing").exists()
    invoke(tmp_path, "../敏感", monkeypatch, capsys, 2)


def test_concurrent_revoke_discards_report(vault, tmp_path, monkeypatch, capsys):
    archive, pid = vault
    aid = add(archive, pid)
    original = Path.open

    def interrupt(self, *args, **kwargs):
        if self.name == aid:
            archive.revoke(pid, aid)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", interrupt)
    invoke(tmp_path, pid, monkeypatch, capsys, 2)


def test_wrong_role_cannot_hide_upload(vault, tmp_path, monkeypatch, capsys):
    archive, pid = vault
    add(archive, pid)
    aid = add(archive, pid)
    row = next(r for r in archive.list(pid) if r["asset_id"] == aid)
    replace(archive, pid, aid, json.dumps(dict(row, role="output")))
    report = invoke(tmp_path, pid, monkeypatch, capsys, 1)
    assert report["issues"] == [{"asset_id": aid, "code": "INVALID_RECORD"}]


def test_derived_and_unregistered_entries_never_opened(vault, tmp_path, monkeypatch, capsys):
    archive, pid = vault
    aid = add(archive, pid)
    row = archive.list(pid)[0]
    child = "ast_" + "a"*24
    out = dict(row, role="output", asset_id=child,
               origin=dict(type="run_output", run_id="run_" + "b"*24, attempt_no=1))
    with archive.ws.store.engine.begin() as db:
        db.exec_driver_sql("INSERT INTO assets(project_id,asset_id,record) VALUES(?,?,?)",
                           (pid, child, json.dumps(out)))
    folder = tmp_path / pid / "files"
    (folder / child).write_bytes(b"not an original")
    (folder / "敏感").mkdir()
    (folder / "敏感" / "child").write_bytes(b"private")
    original = Path.open

    def guard(self, *args, **kwargs):
        if folder in self.parents and self.name != aid:
            pytest.fail("不得打开派生图或未登记项")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    report = invoke(tmp_path, pid, monkeypatch, capsys, 1)
    assert report["verified_originals"] == report["derived_not_checked"] == 1
    assert report["unregistered_entries"] == 1 and not report["issues"]
    assert child not in str(report)


def test_read_error_does_not_echo_path(vault, tmp_path, monkeypatch, capsys):
    archive, pid = vault
    aid = add(archive, pid)
    original = Path.open

    def fail(self, *args, **kwargs):
        if self.name == aid:
            raise PermissionError("敏感文件")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail)
    report = invoke(tmp_path, pid, monkeypatch, capsys, 1)
    assert report["issues"] == [{"asset_id": aid, "code": "READ_FAILED"}]


@pytest.mark.parametrize("column", ["record", "asset_id"])
def test_malformed_sqlite_text_only_rejects_that_entry(vault, tmp_path, monkeypatch, capsys, column):
    archive, pid = vault
    first, bad, last = [add(archive, pid) for _ in range(3)]
    statement = ("UPDATE assets SET record=CAST(x'ff' AS TEXT) WHERE asset_id=?" if column == "record"
                 else "UPDATE assets SET asset_id=CAST(x'ff' AS TEXT) WHERE asset_id=?")
    with archive.ws.store.engine.begin() as db:
        db.exec_driver_sql(statement, (bad,))
    original = Path.open

    def guard(self, *args, **kwargs):
        if self.name == bad:
            pytest.fail("不得读取无效登记的文件")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    report = invoke(tmp_path, pid, monkeypatch, capsys, 1)
    assert report["issues"] == [{"asset_id": bad if column == "record" else None, "code": "INVALID_RECORD"}]
    assert report["verified_originals"] == 2
    assert report["unregistered_entries"] == int(column == "asset_id")
    assert first not in str(report) and last not in str(report)


def test_binary_record_cannot_claim_upload(vault, tmp_path, monkeypatch, capsys):
    archive, pid = vault
    bad = add(archive, pid)
    replace(archive, pid, bad, json.dumps(archive.list(pid)[0]).encode())
    report = invoke(tmp_path, pid, monkeypatch, capsys, 1)
    assert report["issues"] == [{"asset_id": bad, "code": "INVALID_RECORD"}]
    assert not report["verified_originals"]

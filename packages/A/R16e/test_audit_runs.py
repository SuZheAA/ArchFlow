"""在停止写入的模拟库中核对历史。"""
import json
from pathlib import Path
import sys

import pytest

from packages.A.R16b.projects import Projects, ProjectError
from packages.A.R16e import audit
from packages.A.R16e.jobs import failure
from packages.A.R16e.test_jobs import jobs, picture


def opening(j):
    return Projects(j.ws.store.root, read_only=True).for_owner("local")


def finish(j, p, q, key):
    rid = j.submit(p, key, q)[0]["run"]["run_id"]
    j.receive(p, rid, 1, "first", error=failure())
    j.retry(p, rid, 1)
    j.receive(p, rid, 1, "later", error=failure())
    j.receive(p, rid, 2, "second", png=picture())
    return j.receive(p, rid, 2, "second", png=picture())


def replace(j, p, rid, raw):
    with j.ws.store.engine.begin() as db:
        assert db.exec_driver_sql("UPDATE runs SET record=? WHERE project_id=? AND run_id=?",
                                  (raw, p, rid)).rowcount == 1


def cli(j, p, monkeypatch, capsys, expected):
    monkeypatch.setattr(sys, "argv", ["audit", str(j.ws.store.root), p])
    if expected:
        with pytest.raises(SystemExit) as exc:
            audit.main()
        assert exc.value.code == expected
    else:
        audit.main()
    out, err = capsys.readouterr()
    for value in (str(j.ws.store.root), p, "first", "second", "private-message", "ast_", "att_", "run_"):
        assert value not in out + err
    if expected == 2:
        assert not out and err
    else:
        assert not err
        return json.loads(out)


def test_read_only_scope_and_empty(jobs, monkeypatch, capsys):
    j, p, q = jobs
    with pytest.raises(ProjectError, match="READ_ONLY_REQUIRED"):
        audit.inspect_runs(j.ws, p)
    assert cli(j, p, monkeypatch, capsys, 1) == dict(rows=0, issues=[], simulated_results=None)
    other = j.ws.store.for_owner("other").create("私有")["project_id"]
    cli(j, other, monkeypatch, capsys, 2)


def test_stopped_archive_without_opening_files(jobs, monkeypatch, capsys):
    j, p, q = jobs
    finish(j, p, q, "one")
    finish(j, p, q, "two")
    rid = j.submit(p, "three", q)[0]["run"]["run_id"]
    j.receive(p, rid, 1, "first", error=failure())
    j.ws.update(p, expected=j.ws.open(p)["updated_at"], archive=True)
    original = Path.open

    def deny(self, *args, **kw):
        if "files" in self.parts:
            pytest.fail("任务登记检查不得打开图片")
        return original(self, *args, **kw)

    monkeypatch.setattr(Path, "open", deny)
    assert cli(j, p, monkeypatch, capsys, 0) == dict(rows=3, issues=[], simulated_results=2)


@pytest.mark.parametrize("damage,code", [
    ("attempt", "DUPLICATE_ATTEMPT"), ("result", "DUPLICATE_RESULT"),
    ("receipt", "DUPLICATE_RECEIPT"), ("late", "DUPLICATE_RECEIPT"),
    ("orphan", "RESULT_MISMATCH"), ("live", "UNSUPPORTED_MODE"),
    ("bad_status", "ATTEMPT_STATE"), ("metadata", "OUTPUT_CHANGED"),
    ("text", "INVALID_RECORD"), ("mode", "INVALID_RECORD"),
    ("fake", "INVALID_RECORD"), ("binary", "INVALID_RECORD"),
])
def test_defects_discard_total(jobs, damage, code, monkeypatch, capsys):
    j, p, q = jobs
    first = finish(j, p, q, "one")
    item = finish(j, p, q, "two")
    run = item["run"]
    attempts = run["attempts"]
    if damage == "attempt":
        attempts[1]["attempt_id"] = first["run"]["attempts"][0]["attempt_id"]
    elif damage == "result":
        item["result"]["result_id"] = first["result"]["result_id"]
    elif damage == "receipt":
        attempts[1]["receipt_id"] = "first"
    elif damage == "late":
        attempts[1]["late_receipt_ids"].append("later")
    elif damage == "orphan":
        item["result"]["asset_id"] = first["output"]["asset_id"]
    elif damage == "live":
        item["mode"] = "live"
    elif damage == "bad_status":
        attempts[0].update(status="succeeded", error=None)
    elif damage == "metadata":
        item["output"]["filename"] = "changed.png"
    elif damage == "fake":
        item["result"]["simulated"] = "false"
    raw = json.dumps(item)
    if damage == "binary":
        raw = raw.encode()
    elif damage == "text":
        raw = "private-message"
    elif damage == "mode":
        raw = '{"mode":"live",' + raw[1:]
    replace(j, p, run["run_id"], raw)
    report = cli(j, p, monkeypatch, capsys, 1)
    issue = dict(row=2, code=code)
    if damage in ("attempt", "result"):
        issue["related_row"] = 1
    assert report == dict(rows=2, issues=[issue], simulated_results=None)


def test_running_not_equivalent_to_failed(jobs):
    j, p, q = jobs
    j.submit(p, "one", q)
    assert audit.inspect_runs(opening(j), p) == dict(rows=1, simulated_results=None,
                                                    issues=[dict(row=1, code="INTERRUPTION_UNCONFIRMED")])


def test_rejects_changed_snapshot(jobs, monkeypatch):
    j, p, q = jobs
    item = finish(j, p, q, "one")
    original = audit._result

    def changed(*args):
        result = original(*args)
        j.receive(p, item["run"]["run_id"], 1, "new-late", error=failure())
        return result

    monkeypatch.setattr(audit, "_result", changed)
    with pytest.raises(ProjectError, match="VERSION_STALE"):
        audit.inspect_runs(opening(j), p)


def test_bad_text_and_unrelated_project(jobs):
    j, p, q = jobs
    finish(j, p, q, "one")
    second = finish(j, p, q, "two")
    other = j.ws.create("另一个")["project_id"]
    replace(j, p, second["run"]["run_id"], "{")
    with j.ws.store.engine.begin() as db:
        db.exec_driver_sql("UPDATE runs SET record=CAST(x'80' AS TEXT) WHERE idem='one'")
    assert audit.inspect_runs(opening(j), p)["issues"] == [
        dict(row=i, code="INVALID_RECORD") for i in (1, 2)]
    assert audit.inspect_runs(opening(j), other)["rows"] == 0


@pytest.mark.parametrize("field", ["byte_length", "width", "height", "exif_orientation"])
@pytest.mark.parametrize("operation", ["list", "late", "audit"])
def test_output_integers_cannot_be_decimals(jobs, field, operation):
    j, pid, request = jobs
    item = finish(j, pid, request, "first")
    rid = item["run"]["run_id"]
    original = json.dumps(item)
    output = item["output"]
    fields = output["pixel_size"] if field in ("width", "height") else output
    fields[field] = 1.0 if field == "exif_orientation" else float(fields[field])
    altered = json.dumps(item)
    replace(j, pid, rid, altered)
    reader = opening(j)
    try:
        if operation == "audit":
            assert audit.inspect_runs(reader, pid) == dict(
                rows=1, issues=[dict(row=1, code="RESULT_MISMATCH")], simulated_results=None)
        else:
            with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
                if operation == "list":
                    j.list(pid)
                else:
                    j.receive(pid, rid, 1, "another-late", error=failure())
        assert json.dumps(j.read(pid, rid)) == altered
        replace(j, pid, rid, original)
        assert audit.inspect_runs(reader, pid)["simulated_results"] == 1
        assert j.list(pid) == [json.loads(original)]
    finally:
        reader.store.engine.dispose()

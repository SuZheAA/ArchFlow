"""仅测试临时模拟任务。数据库列与账本内容必须属于同一次认领。"""
import json

import pytest

from packages.A.R16b.projects import ProjectError
from packages.A.R16e import jobs as ledger
from packages.A.R16e.test_jobs import jobs, picture


def replace(j, pid, rid, item):
    with j.transaction(pid) as db:
        db.exec_driver_sql("UPDATE runs SET record=? WHERE project_id=? AND run_id=?",
                           (json.dumps(item), pid, rid))


@pytest.mark.parametrize("field", ["project_id", "run_id", "idempotency_key"])
def test_index_and_payload_must_agree(jobs, field):
    j, p, q = jobs
    other = j.ws.create("别处")["project_id"]
    a, _ = j.submit(p, "one", q)
    b, _ = j.submit(other, "two", q)
    rid = a["run"]["run_id"]
    a["run"][field] = b["run"][field]
    replace(j, p, rid, a)
    for operation in (lambda: j.read(p, rid), lambda: j.list(p), lambda: j.submit(p, "one", q),
                      lambda: j.retry(p, rid, 1), lambda: j.receive(p, rid, 1, "reply", png=picture())):
        with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
            operation()
    assert j.list(other) == [b]
    assert not any(j.ws.scope(p, "files").iterdir())
    assert not any(j.ws.scope(other, "files").iterdir())


@pytest.mark.parametrize("operation", ["retry", "receive"])
def test_misplaced_record_cannot_redirect_write(jobs, operation):
    j, p, q = jobs
    other = j.ws.create("项目乙")["project_id"]
    a, _ = j.submit(p, "key", q)
    b, _ = j.submit(other, "key", q)
    rid, second = a["run"]["run_id"], b["run"]["run_id"]
    if operation == "retry":
        b = j.receive(other, second, 1, "timeout", error=ledger.failure())
    replace(j, p, rid, b)
    try:
        if operation == "retry":
            j.retry(p, rid, 1)
        else:
            j.receive(p, rid, 1, "reply", png=picture())
    except ProjectError as exc:
        assert str(exc) == "STATE_INCONSISTENT"
    assert j.read(other, second) == b
    assert not any(j.ws.scope(other, "files").iterdir())


@pytest.mark.parametrize("damage", ["duplicate", "reordered", "number", "missing", "empty"])
def test_attempt_sequence(jobs, damage):
    j, p, q = jobs
    rid = j.submit(p, "key", q)[0]["run"]["run_id"]
    j.receive(p, rid, 1, "timeout", error=ledger.failure())
    a = j.retry(p, rid, 1)
    history = a["run"]["attempts"]
    if damage == "duplicate":
        history[1]["attempt_id"] = history[0]["attempt_id"]
    elif damage == "reordered":
        history.reverse()
    elif damage == "number":
        history[0]["attempt_no"] = True
    elif damage == "missing":
        del history[1]["attempt_id"]
    else:
        history.clear()
    replace(j, p, rid, a)
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        j.read(p, rid)
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        j.receive(p, rid, 1, "late", png=picture())


@pytest.mark.parametrize("kind", ["submit", "retry", "same"])
def test_attempt_collision_rollback(jobs, monkeypatch, kind):
    j, p, q = jobs
    other = j.ws.create("二")["project_id"]
    a, _ = j.submit(p, "one", q)
    rid = a["run"]["run_id"]
    a = j.receive(p, rid, 1, "timeout", error=ledger.failure())
    if kind == "same":
        other = p
        b = a
    elif kind == "retry":
        r = j.submit(other, "one", q)[0]["run"]["run_id"]
        b = j.receive(other, r, 1, "stopped", error=ledger.failure())
    else:
        b = None
    original = ledger.uid
    collision = a["run"]["attempts"][0]["attempt_id"]
    with monkeypatch.context() as m:
        m.setattr(ledger, "uid", lambda prefix: collision if prefix == "att" else original(prefix))
        with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
            if b is None:
                j.submit(other, "one", q)
            else:
                j.retry(other, b["run"]["run_id"], 1)
    assert j.list(other) == ([] if b is None else [b])
    assert j.list(p) == [a]
    fresh = j.submit(other, "one", q)[0] if b is None else j.retry(other, b["run"]["run_id"], 1)
    assert fresh["run"]["attempts"][-1]["attempt_id"] != collision


@pytest.mark.parametrize("action", ["list", "read", "resubmit", "retry", "receive"])
@pytest.mark.parametrize("field", ["project_id", "attempt_id"])
def test_duplicate_key_is_not_a_valid_task(jobs, action, field):
    j, pid, request = jobs
    item, _ = j.submit(pid, "one", request)
    rid = item["run"]["run_id"]
    if action == "retry":
        item = j.receive(pid, rid, 1, "timeout", error=ledger.failure())
    # 最后的值仍然正确。核对方不能各自选取第一个或最后一个值。
    key = json.dumps(field) + ":"
    raw = json.dumps(item)
    assert key in raw
    ambiguous = raw.replace(key, key + '"other",' + key, 1)
    with j.transaction(pid) as db:
        db.exec_driver_sql("UPDATE runs SET record=? WHERE project_id=? AND run_id=?",
                           (ambiguous, pid, rid))
    operations = {
        "list": lambda: j.list(pid),
        "read": lambda: j.read(pid, rid),
        "resubmit": lambda: j.submit(pid, "one", request),
        "retry": lambda: j.retry(pid, rid, 1),
        "receive": lambda: j.receive(pid, rid, 1, "done", png=picture()),
    }
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        operations[action]()
    with j.transaction(pid) as db:
        assert db.exec_driver_sql("SELECT record FROM runs WHERE project_id=? AND run_id=?",
                                  (pid, rid)).scalar_one() == ambiguous
    assert not any(j.ws.scope(pid, "files").iterdir())


@pytest.mark.parametrize("retried", [False, True])
def test_late_receipt_checks_before_append(jobs, retried):
    from packages.A.R16e.audit import _check_receipts

    j, pid, request = jobs
    rid = j.submit(pid, "late", request)[0]["run"]["run_id"]
    if retried:
        j.receive(pid, rid, 1, "first", error=ledger.failure())
        j.retry(pid, rid, 1)
    else:
        j.receive(pid, rid, 1, "first", png=picture())
    before = j.read(pid, rid)
    for invalid in ("  ", "\t", "", None, 5):
        with pytest.raises(ProjectError, match="PARAMETER_INVALID"):
            j.receive(pid, rid, 1, invalid)
        assert j.read(pid, rid) == before
    for receipt in ("first", "first", "different"):
        after = j.receive(pid, rid, 1, receipt)
    assert after["run"]["attempts"][0]["late_receipt_ids"] == ["first", "different"]
    assert after["result"] == before["result"]
    assert _check_receipts(after["run"]) is None


@pytest.mark.parametrize("value", [True, 1.0, "1"])
def test_attempt_numbers_are_strict_integers(jobs, value):
    j, pid, request = jobs
    original, _ = j.submit(pid, "typed", request)
    rid = original["run"]["run_id"]
    with pytest.raises(ProjectError, match="PARAMETER_INVALID"):
        j.receive(pid, rid, value, "not-an-index", error=ledger.failure())
    assert j.read(pid, rid) == original
    failed = j.receive(pid, rid, 1, "first", error=ledger.failure())
    with pytest.raises(ProjectError, match="PARAMETER_INVALID"):
        j.retry(pid, rid, value)
    assert j.read(pid, rid) == failed


def _unchanged(j, pid, rid, item, action):
    replace(j, pid, rid, item)
    saved = {f.name: f.read_bytes() for f in j.ws.scope(pid, "files").iterdir()}
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        action()
    assert j.read(pid, rid) == item
    assert {f.name: f.read_bytes() for f in j.ws.scope(pid, "files").iterdir()} == saved


@pytest.mark.parametrize("operation", ["submit", "retry", "late"])
@pytest.mark.parametrize("damage", ["cross", "blank", "duplicate", "prior", "missing", "result"])
def test_inconsistent_failure_is_not_resumed(jobs, operation, damage):
    j, pid, request = jobs
    rid = j.submit(pid, "repeat", request)[0]["run"]["run_id"]
    j.receive(pid, rid, 1, "first", error=ledger.failure())
    j.retry(pid, rid, 1)
    item = j.receive(pid, rid, 2, "second", error=ledger.failure())
    first, second = item["run"]["attempts"]
    if damage == "cross":
        first["late_receipt_ids"] = ["second"]
    elif damage == "blank":
        first["receipt_id"] = "  "
    elif damage == "duplicate":
        second["late_receipt_ids"] = ["late", "late"]
    elif damage == "prior":
        first.update(status="succeeded", error=None)
    elif damage == "missing":
        second["receipt_id"] = None
    else:
        item["result"] = {"simulated": True}
    actions = {
        "submit": lambda: j.submit(pid, "repeat", request),
        "retry": lambda: j.retry(pid, rid, 2),
        "late": lambda: j.receive(pid, rid, 1, "another", error=ledger.failure()),
    }
    _unchanged(j, pid, rid, item, actions[operation])


@pytest.mark.parametrize("damage", ["receipt", "late", "wrong_state", "output"])
def test_inconsistent_running_cannot_publish(jobs, damage):
    j, pid, request = jobs
    item, _ = j.submit(pid, "running", request)
    run = item["run"]
    rid = run["run_id"]
    if damage == "receipt":
        run["attempts"][0]["receipt_id"] = "already"
    elif damage == "late":
        run["attempts"][0]["late_receipt_ids"] = ["already"]
    elif damage == "wrong_state":
        run["status"] = "failed"
    else:
        item["output"] = {}
    _unchanged(j, pid, rid, item, lambda: j.receive(pid, rid, 1, "new", png=picture()))


@pytest.mark.parametrize("damage", ["asset", "attempt", "origin", "result", "absent"])
def test_inconsistent_success_cannot_accept_late(jobs, damage):
    j, pid, request = jobs
    rid = j.submit(pid, "done", request)[0]["run"]["run_id"]
    item = j.receive(pid, rid, 1, "winner", png=picture())
    if damage == "asset":
        item["result"]["asset_id"] = ledger.uid("ast")
    elif damage == "attempt":
        item["run"]["effective_attempt_no"] = None
    elif damage == "origin":
        item["output"]["origin"]["run_id"] = ledger.uid("run")
    elif damage == "result":
        item["result"]["simulated"] = False
    else:
        del item["result"]
    _unchanged(j, pid, rid, item, lambda: j.receive(pid, rid, 1, "another", png=picture()))


@pytest.mark.parametrize("damage", ["utf8", "utf16", "deep"])
@pytest.mark.parametrize("action", ["read", "list", "submit", "retry", "receive", "late"])
def test_invalid_storage_keeps_original_record(jobs, damage, action):
    j, p, q = jobs
    a, _ = j.submit(p, "one", q)
    rid = a["run"]["run_id"]
    if action in ("retry", "late"):
        a = j.receive(p, rid, 1, "timeout", error=ledger.failure())
    # JSON 解码器也会接受二进制输入。不能把已被停写审计拒绝的行改写回正常文本。
    raw = json.dumps(a).encode("utf-16" if damage == "utf16" else "utf-8")
    if damage == "deep":
        raw = "[" * 3000 + "0" + "]" * 3000
    with j.transaction(p) as db:
        assert db.exec_driver_sql("UPDATE runs SET record=? WHERE project_id=? AND run_id=?",
                                  (raw, p, rid)).rowcount == 1
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        if action == "read":
            j.read(p, rid)
        elif action == "list":
            j.list(p)
        elif action == "submit":
            j.submit(p, "one", q)
        elif action == "retry":
            j.retry(p, rid, 1)
        else:
            j.receive(p, rid, 1, "reply", png=picture())
    with j.ws.store.engine.connect() as db:
        assert db.exec_driver_sql("SELECT record FROM runs WHERE project_id=? AND run_id=?",
                                  (p, rid)).scalar_one() == raw
    assert not any(j.ws.scope(p, "files").iterdir())


@pytest.mark.parametrize("damage", [
    "false_terminal", "mode", "receipt", "output", "origin", "missing", "cross", "schema",
])
def test_list_rejects_inconsistent_history(jobs, damage):
    j, pid, request = jobs
    other = j.ws.create("二")["project_id"]
    control, _ = j.submit(other, "same", request)
    item, _ = j.submit(pid, "same", request)
    rid = item["run"]["run_id"]
    if damage == "false_terminal":
        item["run"]["status"] = "failed"
    else:
        j.receive(pid, rid, 1, "first", error=ledger.failure())
        j.retry(pid, rid, 1)
        item = j.receive(pid, rid, 2, "second", png=picture())
        if damage == "mode":
            item["mode"] = "live"
        elif damage == "receipt":
            item["run"]["attempts"][-1]["receipt_id"] = None
        elif damage == "output":
            item["result"]["attempt_no"] = 1
        elif damage == "origin":
            item["output"]["origin"]["run_id"] = ledger.uid("run")
        elif damage == "missing":
            del item["output"]
        elif damage == "cross":
            item["run"]["attempts"][0]["late_receipt_ids"] = ["second"]
        else:
            item["run"]["unexpected"] = True
    # 最早一条损坏时也不能把较新记录当作完整列表。
    latest, _ = j.submit(pid, "later", request)
    reader = ledger.Jobs(j.ws)
    _unchanged(j, pid, rid, item, lambda: reader.list(pid))
    assert reader.read(pid, latest["run"]["run_id"]) == latest
    assert reader.list(other) == [control]


def test_list_preserves_history_without_executor(jobs):
    j, pid, request = jobs
    rid = j.submit(pid, "first", request)[0]["run"]["run_id"]
    j.receive(pid, rid, 1, "timeout", error=ledger.failure())
    j.retry(pid, rid, 1)
    j.receive(pid, rid, 2, "done", png=picture())
    first = j.receive(pid, rid, 2, "done", png=picture())
    next_item, _ = j.submit(pid, "second", request)
    assert ledger.Jobs(j.ws).list(pid) == [next_item, first]

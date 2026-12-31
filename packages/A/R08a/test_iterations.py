import pytest
from packages.A.R04c.test_workflow import project, ready, w, Projects, ProjectError
from packages.A.R08a.history import History, MIGRATIONS


def start(root):
    flow, pid = project(root)
    flow.archive.ws.store.migrate(extensions=MIGRATIONS)
    return History(flow), pid


def run(history, pid, seed=42, reference=None):
    flow = history.flow
    if reference is None:
        view, brief, _ = ready(flow, pid, "RH-P")
    else:
        view, brief = reference
    key = flow.configure(pid, brief["design_brief_id"], 1, view["source_view_id"], seed)
    first, created = flow.submit(pid, key, "seed-"+str(seed))
    assert created
    rid = first["run"]["run_id"]
    flow.execute(pid, key, rid, 1)
    return key, rid, (view, brief)


def save(h, pid, item, parent=None, decision="keep"):
    return h.save(pid, *item[:2], parent=parent, decision=decision,
                  reason="调整光影", comment="保留入口")


def test_fork_restart_and_archive(tmp_path, monkeypatch):
    h, pid = start(tmp_path)
    one = run(h, pid)
    parent = save(h, pid, one)
    assert save(h, pid, one) == parent
    left = save(h, pid, run(h, pid, 17, one[2]), parent, "revise")
    right = save(h, pid, run(h, pid, 23, one[2]), parent, "reject")
    assert len({parent, left, right}) == 3
    def no_execution(*args):
        pytest.fail("历史读取不能触发推理")
    monkeypatch.setattr(w, "simulate", no_execution)
    reopened = History(w.Workflow(Projects(tmp_path).for_owner("local")))
    tree = reopened.tree(pid)
    assert [n["parent"] for n in tree] == [None, parent, parent]
    assert [n["decision"] for n in tree] == ["keep", "revise", "reject"]
    before = reopened.trace(pid, parent)[0]
    for version, seed in [(left, 17), (right, 23)]:
        base, tip = reopened.trace(pid, version)
        assert base == before and tip["parent"] == parent
        assert tip["candidate"]["settings"][0]["value"] == seed
        assert base["candidate"]["asset_id"] != tip["candidate"]["asset_id"]
        assert tip["reason"] == "调整光影" and tip["comment"] == "保留入口"
    h.ws.update(pid, expected=h.ws.open(pid)["updated_at"], archive=True)
    assert reopened.trace(pid, parent)[0] == before
    with pytest.raises(ProjectError, match="PROJECT_ARCHIVED"):
        save(h, pid, one)


def test_incomplete_and_cross_project(tmp_path):
    h, pid = start(tmp_path)
    other = h.ws.create("另一个")["project_id"]
    one = run(h, pid)
    version = save(h, pid, one)
    another = run(h, other)
    with pytest.raises(ProjectError):
        save(h, other, another, version)
    with pytest.raises(ProjectError):
        h.trace(other, version)
    with pytest.raises(ProjectError):
        History(w.Workflow(Projects(tmp_path).for_owner("someone"))).tree(pid)
    rec, _ = h.flow.submit(pid, one[0], "unfinished")
    rid = rec["run"]["run_id"]
    with pytest.raises(ProjectError):
        save(h, pid, (one[0], rid))
    h.flow._bound(pid, one[0]).receive(pid, rid, 1, "timeout", error=w.failure())
    with pytest.raises(ProjectError):
        save(h, pid, (one[0], rid))
    mismatch = run(h, pid, 7, one[2])
    with pytest.raises(ProjectError):
        save(h, pid, (one[0], mismatch[1]))
    assert not h.tree(other) and len(h.tree(pid)) == 1


def test_revocation_and_missing_parts(tmp_path):
    h, pid = start(tmp_path)
    one = run(h, pid)
    first = save(h, pid, one)
    second = save(h, pid, run(h, pid, 11, one[2]), first)
    output = h.trace(pid, first)[0]["candidate"]["asset_id"]
    path = h.ws.scope(pid, "files") / output
    raw = path.read_bytes()
    path.write_bytes(b"bad")
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        h.trace(pid, second)
    path.write_bytes(raw)
    assert len(h.trace(pid, second)) == 2
    h.flow.archive.revoke(pid, one[2][0]["asset_id"])
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        h.trace(pid, second)
    with pytest.raises(ProjectError):
        save(h, pid, one, first)


def test_corrupt_record_not_overwritten_and_rollback_guard(tmp_path):
    h, pid = start(tmp_path)
    one = run(h, pid)
    v = save(h, pid, one)
    with h.ws.store.engine.begin() as db:
        db.exec_driver_sql("UPDATE iterations SET record='{}' WHERE version_id=?", (v,))
    for fn in (lambda: save(h, pid, one), lambda: h.trace(pid, v), lambda: h.tree(pid)):
        with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
            fn()
    with pytest.raises(RuntimeError, match="已有设计迭代"):
        h.ws.store.migrate(extensions=MIGRATIONS, target="0005", rollback=True)


def test_migration_empty_repeat_previous_and_rollback(tmp_path):
    store = Projects(tmp_path)
    store.migrate(extensions=MIGRATIONS)
    store.migrate(extensions=MIGRATIONS)
    store.migrate(extensions=MIGRATIONS, target="0005", rollback=True)
    pid = store.for_owner("local").create("旧项目")["project_id"]
    store.migrate(extensions=MIGRATIONS)
    h = History(w.Workflow(store.for_owner("local")))
    assert h.tree(pid) == []
    for text in ["", " ", "x"*1001, "a\u200fb", None]:
        with pytest.raises(ProjectError, match="PARAMETER_INVALID"):
            h.save(pid, "", "", reason=text, decision="keep", comment="说明")


def test_late_receipt_and_loss_of_one_branch(tmp_path):
    h, pid = start(tmp_path)
    base = run(h, pid)
    root = save(h, pid, base)
    one = run(h, pid, 2, base[2])
    two = run(h, pid, 3, base[2])
    left = save(h, pid, one, root)
    right = save(h, pid, two, root)
    old = h.trace(pid, right)
    h.flow._bound(pid, two[0]).receive(pid, two[1], 1, "late", png=b"invalid")
    assert h.trace(pid, right) == old and save(h, pid, two, root) == right
    (h.ws.scope(pid, "tasks") / (one[0]+".json")).unlink()
    with pytest.raises(ProjectError, match="REF_MISSING"):
        h.trace(pid, left)
    assert h.trace(pid, right) == old
    with h.ws.store.engine.begin() as db:
        db.exec_driver_sql("DELETE FROM iterations WHERE version_id=?", (root,))
    for read in [lambda: h.tree(pid), lambda: h.trace(pid, right)]:
        with pytest.raises(ProjectError, match="REF_MISSING"):
            read()


def test_concurrent_identical_decisions(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    h, pid = start(tmp_path)
    item = run(h, pid)
    with ThreadPoolExecutor(max_workers=3) as workers:
        versions = list(workers.map(lambda _: save(h, pid, item), range(3)))
    assert len(set(versions)) == len(h.tree(pid)) == 1


def test_revocation_before_trace_returns(tmp_path, monkeypatch):
    h, pid = start(tmp_path)
    first = run(h, pid)
    vid = save(h, pid, first)
    original = h._trace

    def revoke_after_read(*args):
        result = original(*args)
        h.flow.archive.revoke(pid, first[2][0]["asset_id"])
        return result

    monkeypatch.setattr(h, "_trace", revoke_after_read)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        h.trace(pid, vid)


def test_incomplete_run_is_controlled(tmp_path):
    import json
    h, pid = start(tmp_path)
    first = run(h, pid)
    vid = save(h, pid, first)
    with h.ws.store.engine.begin() as db:
        row = json.loads(db.exec_driver_sql("SELECT record FROM runs").scalar_one())
        del row["run"]["attempts"]
        db.exec_driver_sql("UPDATE runs SET record=?", (json.dumps(row),))
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        save(h, pid, first)
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        h.trace(pid, vid)

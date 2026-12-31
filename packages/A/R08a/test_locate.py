"""服务丢失回执时，按原始取舍定位已保存版本。只用临时模拟库。"""
import pytest

from packages.A.R04c.test_workflow import project, ready
from packages.A.R08a.history import History, MIGRATIONS
from packages.A.R08a.test_iterations import Projects, ProjectError, run, save, start, w


def locate(history, pid, item, **changes):
    args = dict(attempt_no=1, parent=None, decision="keep", reason="调整光影", comment="保留入口")
    return history.locate(pid, *item[:2], **dict(args, **changes))


def test_restart_read_only_exact_decision(tmp_path, monkeypatch):
    h, pid = start(tmp_path)
    root = run(h, pid)
    parent = save(h, pid, root)
    item = run(h, pid, 17, root[2])
    version = save(h, pid, item, parent, "revise")
    alternate = save(h, pid, item, parent, "reject")
    before = h.tree(pid)
    h.ws.store.engine.dispose()

    def forbidden(*args, **kwargs):
        pytest.fail("定位不能保存、运行、迁移或扫描版本目录")

    db = Projects(tmp_path, read_only=True)
    try:
        reader = History(w.Workflow(db.for_owner("local")))
        with monkeypatch.context() as patch:
            for obj, key in [(History, "tree"), (History, "save"), (Projects, "migrate"),
                             (w, "simulate"), (w.Workflow, "submit"), (w.Workflow, "execute"),
                             (w.Workflow, "retry"), (w.Workflow, "configure")]:
                patch.setattr(obj, key, forbidden)
            assert locate(reader, pid, root) == parent
            assert locate(reader, pid, item, parent=parent, decision="revise") == version
            assert locate(reader, pid, item, parent=parent, decision="reject") == alternate
            for change in (dict(parent=None), dict(decision="keep"), dict(reason="调整材质"),
                           dict(comment="另一个意见"), dict(parent=alternate)):
                args = dict(parent=parent, decision="revise")
                with pytest.raises(ProjectError, match="REF_MISSING"):
                    locate(reader, pid, item, **dict(args, **change))
        assert reader.tree(pid) == before
    finally:
        db.engine.dispose()


def test_unsaved_is_not_created_and_normalization_matches_save(tmp_path):
    h, pid = start(tmp_path)
    item = run(h, pid)
    with pytest.raises(ProjectError, match="REF_MISSING"):
        locate(h, pid, item)
    assert not h.tree(pid)
    v = h.save(pid, *item[:2], decision="keep", reason="光影 café", comment="保留入口")
    assert locate(h, pid, item, reason=" 光影 cafe\u0301 ", comment=" 保留入口 ") == v
    for change in (dict(attempt_no=True), dict(attempt_no=0), dict(attempt_no="1"),
                   dict(parent=[]), dict(decision="unknown"), dict(comment="\u200d"), dict(reason=" ")):
        with pytest.raises(ProjectError, match="PARAMETER_INVALID"):
            locate(h, pid, item, **change)
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
        locate(h, pid, item, attempt_no=2)
    assert len(h.tree(pid)) == 1


def test_wrong_scope_and_archived_parent(tmp_path):
    h, pid = start(tmp_path)
    other = h.ws.create("另一个")["project_id"]
    item = run(h, pid)
    first = save(h, pid, item)
    second = run(h, pid, 17, item[2])
    with pytest.raises(ProjectError):
        locate(h, other, item)
    with pytest.raises(ProjectError):
        locate(History(w.Workflow(h.ws.store.for_owner("other"))), pid, item)
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
        locate(h, pid, (item[0], second[1]))
    h.ws.update(pid, expected=h.ws.open(pid)["updated_at"], archive=True)
    assert locate(h, pid, item) == first


def test_parent_damage_and_revocation_during_lookup(tmp_path, monkeypatch):
    h, pid = start(tmp_path)
    root = run(h, pid)
    parent = save(h, pid, root)
    item = run(h, pid, 17, root[2])
    save(h, pid, item, parent)
    asset = h.trace(pid, parent)[0]["candidate"]["asset_id"]
    path = h.ws.scope(pid, "files") / asset
    original = path.read_bytes()
    path.write_bytes(b"broken")
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        locate(h, pid, item, parent=parent)
    path.write_bytes(original)
    trace = h._trace

    def revoked(*args):
        rows = trace(*args)
        h.flow.archive.revoke(pid, asset)
        return rows

    monkeypatch.setattr(h, "_trace", revoked)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        locate(h, pid, item, parent=parent)


def test_only_effective_retry_survives_late_first_attempt(tmp_path, monkeypatch):
    h, pid = start(tmp_path)
    flow = h.flow
    _, _, key = ready(flow, pid, "SU-O")
    task, _ = flow.submit(pid, key, "retry")
    rid = task["run"]["run_id"]
    with monkeypatch.context() as patch:
        patch.setattr(w, "simulate", lambda *_: b"invalid")
        flow.execute(pid, key, rid, 1)
    item = key, rid
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        locate(h, pid, item)
    flow.retry(pid, key, rid, 1)
    flow.execute(pid, key, rid, 2)
    version = save(h, pid, item)
    flow._bound(pid, key).receive(pid, rid, 1, "late", png=b"bad")
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
        locate(h, pid, item)
    assert locate(h, pid, item, attempt_no=2) == version


def test_old_database_and_damaged_timestamp(tmp_path):
    flow, pid = project(tmp_path)
    store = flow.archive.ws.store
    store.migrate(extensions=MIGRATIONS, target="0006")
    h = History(flow)
    item = run(h, pid)
    older = save(h, pid, item)
    assert locate(h, pid, item) == older
    store.migrate(extensions=MIGRATIONS)
    assert locate(h, pid, item) == older
    assert h.trace(pid, older)[0]["recorded_at"] is None
    version = save(h, pid, item, older)
    with store.engine.begin() as db:
        db.exec_driver_sql("UPDATE iterations SET recorded_sha256=? WHERE version_id=?", ("0"*64, version))
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        locate(h, pid, item, parent=older)
    assert locate(h, pid, item) == older


@pytest.mark.parametrize("case", ["RH-P", "RH-O", "SU-P", "SU-O"])
def test_parent_geometry_must_match_saved_view(tmp_path, case):
    import json

    h, pid = start(tmp_path)
    view, brief, _ = ready(h.flow, pid, case)
    one = run(h, pid, 31, (view, brief))
    root = save(h, pid, one)
    # 子版沿用另一条合法输入。仅复核叶子无法发现父版登记漂移。
    other = ready(h.flow, pid, case[:-1] + ("O" if case.endswith("P") else "P"))
    two = run(h, pid, 32, other[:2])
    child = save(h, pid, two, root, "revise")
    separate = save(h, pid, two)
    before = h.tree(pid)
    original, normal = view["asset_id"], view["normalization"]["asset_id"]

    def replace(aid, record):
        with h.ws.store.engine.begin() as db:
            db.exec_driver_sql("UPDATE assets SET record=? WHERE project_id=? AND asset_id=?",
                               (record, pid, aid))

    for aid, field in [(original, "size"), (original, "orientation"),
                       (normal, "size"), (normal, "orientation")]:
        with h.ws.store.engine.connect() as db:
            raw = db.exec_driver_sql("SELECT record FROM assets WHERE project_id=? AND asset_id=?",
                                     (pid, aid)).scalar_one()
        row = json.loads(raw)
        if field == "size":
            row["pixel_size"]["width"] += 1
        else:
            row["exif_orientation"] = 6
        try:
            replace(aid, json.dumps(row))
            assert locate(h, pid, two) == separate
            with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
                h.trace(pid, child)
            with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
                locate(h, pid, two, parent=root, decision="revise")
            with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
                save(h, pid, two, root, "reject")
            assert h.tree(pid) == before
        finally:
            replace(aid, raw)
        assert locate(h, pid, two, parent=root, decision="revise") == child

    h.ws.update(pid, archive=True, expected=h.ws.open(pid)["updated_at"])
    assert [x["version_id"] for x in h.trace(pid, child)] == [root, child]
    assert h.tree(pid) == before


@pytest.mark.parametrize("action", ["save", "repeat", "trace", "locate"])
def test_configuration_changes_before_commit_or_return(tmp_path, monkeypatch, action):
    from sqlalchemy import event

    h, pid = start(tmp_path)
    engine = h.ws.store.engine
    try:
        root = run(h, pid)
        parent = save(h, pid, root)
        item = run(h, pid, 17, root[2])
        child = None if action == "save" else save(h, pid, item, parent)
        before = h.tree(pid)
        writing = action in ("save", "repeat")
        key = root[0] if writing else item[0]
        path = h.ws.scope(pid, "tasks") / (key + ".json")
        raw = path.read_bytes()
        changed = []
        original = h._candidate

        def damage():
            assert not changed
            path.write_bytes(raw[:-1] + b" ")
            changed.append(True)

        def after_insert(conn, cursor, statement, *args):
            if statement.lstrip().upper().startswith("INSERT INTO ITERATIONS"):
                damage()

        def during_check(project, config, *args, **kwargs):
            result = original(project, config, *args, **kwargs)
            if config == (item[0] if writing else root[0]):
                damage()
            return result

        if action == "save":
            event.listen(engine, "after_cursor_execute", after_insert)
        try:
            with monkeypatch.context() as patch:
                if action != "save":
                    patch.setattr(h, "_candidate", during_check)
                with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
                    if writing:
                        save(h, pid, item, parent)
                    elif action == "trace":
                        h.trace(pid, child)
                    else:
                        locate(h, pid, item, parent=parent)
        finally:
            if action == "save":
                event.remove(engine, "after_cursor_execute", after_insert)
            path.write_bytes(raw)
        assert changed == [True] and h.tree(pid) == before
        version = save(h, pid, item, parent)
        assert child is None or child == version
        assert locate(h, pid, item, parent=parent) == version
        assert len(h.tree(pid)) == 2
    finally:
        engine.dispose()

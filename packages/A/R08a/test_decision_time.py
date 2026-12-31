"""UTC 首次登记时间独立于版本号。只使用临时模拟库。"""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from packages.A.R02b.compiler import digest
from packages.A.R04c.test_workflow import project
from packages.A.R08a import history
from packages.A.R08a.test_iterations import Projects, ProjectError, run, save, start, w

FIRST = "2026-12-01T03:04:05.123456Z"
SECOND = "2026-12-01T03:05:00.654321Z"


def test_first_save_and_concurrent_replay(tmp_path, monkeypatch):
    h, pid = start(tmp_path)
    item = run(h, pid)
    monkeypatch.setattr(history, "timestamp", lambda: FIRST)
    with ThreadPoolExecutor(3) as workers:
        ids = list(workers.map(lambda _: save(h, pid, item), range(3)))
    assert len(set(ids)) == 1
    version = ids[0]
    monkeypatch.setattr(history, "timestamp", lambda: SECOND)
    assert save(h, pid, item) == version
    child = save(h, pid, item, version, "revise")
    with h.ws.store.engine.connect() as db:
        rows = db.exec_driver_sql("SELECT version_id,record FROM iterations ORDER BY rowid").all()
    assert [digest(json.loads(raw)) for _, raw in rows] == [version, child]
    reopened = history.History(w.Workflow(Projects(tmp_path, read_only=True).for_owner("local")))
    for values in (reopened.tree(pid), reopened.trace(pid, child)):
        assert [r["recorded_at"] for r in values] == [FIRST, SECOND]
    assert len(rows) == 2


def test_old_database_preserves_unknown_time_and_number(tmp_path, monkeypatch):
    flow, pid = project(tmp_path)
    store = flow.archive.ws.store
    store.migrate(extensions=history.MIGRATIONS, target="0006")
    h = history.History(flow)
    item = run(h, pid)
    old = save(h, pid, item)
    assert h.trace(pid, old)[0]["recorded_at"] is None
    with store.engine.connect() as db:
        before = db.exec_driver_sql("SELECT record FROM iterations").scalar_one()
    store.migrate(extensions=history.MIGRATIONS)
    store.migrate(extensions=history.MIGRATIONS)
    monkeypatch.setattr(history, "timestamp", lambda: SECOND)
    assert save(h, pid, item) == old
    assert h.tree(pid)[0]["recorded_at"] is None
    child = save(h, pid, item, old, "revise")
    assert [r["recorded_at"] for r in h.trace(pid, child)] == [None, SECOND]
    with store.engine.connect() as db:
        assert db.exec_driver_sql("SELECT record FROM iterations WHERE version_id=?", (old,)).scalar_one() == before
    with pytest.raises(RuntimeError, match="已有设计迭代"):
        store.migrate(extensions=history.MIGRATIONS, target="0006", rollback=True)
    assert h.trace(pid, child)[-1]["recorded_at"] == SECOND


@pytest.mark.parametrize("corrupt", ["date", "pair", "swap", "hash"])
def test_damaged_stamp_blocks_parent_chain_and_replay(tmp_path, monkeypatch, corrupt):
    h, pid = start(tmp_path)
    item = run(h, pid)
    monkeypatch.setattr(history, "timestamp", lambda: FIRST)
    one = save(h, pid, item)
    two = save(h, pid, item, one, "revise")
    with h.ws.store.engine.begin() as db:
        if corrupt == "date":
            stamp = "2026-02-30T11:00:00.000000Z"
            pair = stamp, digest(dict(project_id=pid, version_id=one, recorded_at=stamp))
        elif corrupt == "pair":
            pair = None, "a" * 64
        elif corrupt == "swap":
            pair = tuple(db.exec_driver_sql(
                "SELECT recorded_at,recorded_sha256 FROM iterations WHERE version_id=?", (two,)).one())
        else:
            pair = SECOND, "f" * 64
        db.exec_driver_sql("UPDATE iterations SET recorded_at=?,recorded_sha256=? WHERE version_id=?", (*pair, one))
    for read in [lambda: save(h, pid, item), lambda: h.tree(pid), lambda: h.trace(pid, two)]:
        with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
            read()


def test_bad_clock_rolls_back(tmp_path, monkeypatch):
    h, pid = start(tmp_path)
    item = run(h, pid)
    monkeypatch.setattr(history, "timestamp", lambda: "2026-12-03T11:00:00")
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        save(h, pid, item)
    assert h.tree(pid) == []


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("replay", [True, False])
@pytest.mark.parametrize("target", ["single", "ancestor", "leaf"])
def test_save_window(tmp_path, monkeypatch, legacy, replay, target):
    from datetime import datetime, timezone
    from packages.A.R16c import archive

    flow, pid = project(tmp_path)
    store = flow.archive.ws.store
    if legacy:
        store.migrate(extensions=history.MIGRATIONS, target="0006")
    else:
        store.migrate(extensions=history.MIGRATIONS)
    h = history.History(flow)
    parent = None
    if target != "single":
        prior = run(h, pid, 17)
        parent = save(h, pid, prior)
    item = run(h, pid, 23)
    if replay:
        saved = save(h, pid, item, parent)
    subject = prior if target == "ancestor" else item
    aid = subject[2][0]["normalization"]["asset_id"]
    if target != "single":
        assert prior[2][0]["normalization"]["asset_id"] != item[2][0]["normalization"]["asset_id"]
    with store.engine.begin() as db:
        changed = db.exec_driver_sql(
            "UPDATE assets SET record=json_set(record,'$.rights.expires_at',?) "
            "WHERE project_id=? AND asset_id=?", ("2030-01-01T00:00:00Z", pid, aid))
        assert changed.rowcount == 1

    def snapshot():
        with store.engine.connect() as db:
            return db.exec_driver_sql("SELECT * FROM iterations ORDER BY rowid").all()

    class Clock(datetime):
        instant = datetime(2029, 12, 31, 23, 59, 59, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(archive, "datetime", Clock)
    before = snapshot()
    recorded = history._recorded
    changed_at = []

    def cross_deadline(project_id, version, value, checksum):
        result = recorded(project_id, version, value, checksum)
        if version != parent:
            changed_at.append(version)
            Clock.instant = datetime(2030, 1, 1, tzinfo=timezone.utc)
        return result

    with monkeypatch.context() as m:
        m.setattr(history, "_recorded", cross_deadline)
        try:
            save(h, pid, item, parent)
        except ProjectError as exc:
            error = str(exc)
        else:
            error = None
    assert len(changed_at) == 1
    assert snapshot() == before and error == "AUTH_DENIED"
    if replay:
        assert changed_at == [saved]
    denied = history.History(w.Workflow(Projects(tmp_path, read_only=True).for_owner("local")))
    with pytest.raises(ProjectError, match="AUTH_DENIED" if replay else "REF_MISSING"):
        denied.trace(pid, changed_at[0])
    assert snapshot() == before


@pytest.mark.parametrize("change", ["none", "expiry", "revocation"])
def test_save_window_writer_wait(tmp_path, monkeypatch, change):
    from datetime import datetime, timezone
    from threading import Event
    from sqlalchemy import event
    from packages.A.R16c import archive

    h, pid = start(tmp_path)
    item = run(h, pid)
    engine = h.ws.store.engine
    aid = item[2][0]["asset_id"]
    waiting = Event()

    class Clock(datetime):
        instant = datetime(2036, 12, 30, 23, 59, 59, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    def observe(conn, cursor, statement, parameters, context, many):
        if statement == "BEGIN IMMEDIATE":
            waiting.set()

    monkeypatch.setattr(archive, "datetime", Clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with engine.begin() as writer:
                writer.exec_driver_sql("BEGIN IMMEDIATE")
                event.listen(engine, "before_cursor_execute", observe)
                pending = pool.submit(save, h, pid, item)
                assert waiting.wait(3) and not pending.done()
                if change == "revocation":
                    updated = writer.exec_driver_sql(
                        "UPDATE assets SET record=json_set(record,'$.rights.revoked_at',?) "
                        "WHERE project_id=? AND asset_id=?", ("2036-12-30T23:59:59Z", pid, aid))
                    assert updated.rowcount == 1
                if change == "expiry":
                    Clock.instant = datetime(2036, 12, 31, tzinfo=timezone.utc)
            if change == "none":
                version = pending.result(timeout=8)
                assert [row["version_id"] for row in h.tree(pid)] == [version]
            else:
                with pytest.raises(ProjectError, match="AUTH_DENIED"):
                    pending.result(timeout=8)
                assert h.tree(pid) == []
        finally:
            if event.contains(engine, "before_cursor_execute", observe):
                event.remove(engine, "before_cursor_execute", observe)

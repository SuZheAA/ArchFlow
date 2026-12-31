"""仅在合成项目上测试停写副本预检，不触发宿主和真实推理。"""
import json
from pathlib import Path
import sys

import pytest

from packages.A.R02b.compiler import digest
from packages.A.R08a import audit_history as audit
from packages.A.R08a.test_iterations import Projects, ProjectError, run, save, start
from packages.A.R16e.jobs import Jobs, failure


@pytest.fixture
def history(tmp_path):
    h, pid = start(tmp_path)
    item = run(h, pid)
    root = save(h, pid, item)
    child = save(h, pid, item, root, "revise")
    reader = Projects(tmp_path, read_only=True).for_owner("local")
    return h, reader, pid, root, child, item


def edit(h, pid, child, fn):
    with h.ws.store.engine.begin() as db:
        raw, when = db.exec_driver_sql(
            "SELECT record,recorded_at FROM iterations WHERE project_id=? AND version_id=?",
            (pid, child)).one()
        record = json.loads(raw)
        fn(record)
        vid = digest(record)
        checksum = digest(dict(project_id=pid, version_id=vid, recorded_at=when))
        assert db.exec_driver_sql(
            "UPDATE iterations SET version_id=?,record=?,recorded_sha256=? WHERE project_id=? AND version_id=?",
            (vid, json.dumps(record), checksum, pid, child)).rowcount == 1


def test_archive_cli_no_material_read(history, monkeypatch, capsys):
    h, reader, pid, root, child, item = history
    h.ws.update(pid, expected=h.ws.open(pid)["updated_at"], archive=True)
    with pytest.raises(ProjectError, match="READ_ONLY_REQUIRED"):
        audit.inspect_history(h.ws, pid)
    original = Path.open

    def guard(self, *args, **kwargs):
        if "files" in self.parts or "tasks" in self.parts:
            pytest.fail("登记核对不能打开素材或配置")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    monkeypatch.setattr(sys, "argv", ["audit_history", str(reader.store.root), pid])
    audit.main()
    out, err = capsys.readouterr()
    assert not err and json.loads(out) == dict(run_rows=1, run_issues=[], versions_checked=True,
                                              version_issues=[], linked_versions=2)


@pytest.mark.parametrize("field", ["result_id", "run_id", "original_id", "attempt_no", "settings",
                                    "configuration", "simulated", "source_view_id", "sha256", "brief"])
def test_digest_alone_not_enough(history, field):
    h, reader, pid, root, child, item = history
    values = dict(attempt_no=True, simulated=1, settings=[], brief=None, run_id=[])
    edit(h, pid, child, lambda row: row["candidate"].update({field: values.get(field, "wrong")}))
    report = audit.inspect_history(reader, pid)
    assert report["linked_versions"] is None
    assert report["version_issues"] == [dict(row=2, code="RESULT_MISMATCH")]


def test_bad_ancestor_blocks_descendant(history):
    h, reader, pid, root, child, item = history
    with h.ws.store.engine.begin() as db:
        db.exec_driver_sql("UPDATE iterations SET recorded_sha256=? WHERE version_id=?", ("0"*64, root))
    report = audit.inspect_history(reader, pid)
    assert report["linked_versions"] is None
    assert report["version_issues"] == [dict(row=1, code="INVALID_VERSION"),
                                        dict(row=2, code="PARENT_UNVERIFIED")]


def test_missing_parent_cli(history, monkeypatch, capsys):
    h, reader, pid, root, child, item = history
    edit(h, pid, child, lambda row: row.update(parent="f"*64))
    monkeypatch.setattr(sys, "argv", ["audit_history", str(reader.store.root), pid])
    with pytest.raises(SystemExit) as exc:
        audit.main()
    assert exc.value.code == 1
    out, err = capsys.readouterr()
    assert not err and all(value not in out for value in [root, child, pid, str(reader.store.root), item[1]])
    assert json.loads(out)["version_issues"] == [dict(row=2, code="PARENT_UNVERIFIED")]


def test_duplicate_prevents_counting_history(history, monkeypatch):
    h, reader, pid, root, child, item = history
    original = Jobs(h.ws).read(pid, item[1])["run"]["attempts"][0]["attempt_id"]
    another = run(h, pid, 23, item[2])
    with h.ws.store.engine.begin() as db:
        db.exec_driver_sql(
            "UPDATE runs SET record=json_set(record,'$.run.attempts[0].attempt_id',?) WHERE run_id=?",
            (original, another[1]))
    monkeypatch.setattr(audit, "_linked", lambda *_: pytest.fail("不得继续追溯"))
    report = audit.inspect_history(reader, pid)
    assert report["run_issues"] == [dict(row=2, related_row=1, code="DUPLICATE_ATTEMPT")]
    assert report["linked_versions"] is None and not report["versions_checked"]


def test_late_receipt_while_scanning(history, monkeypatch):
    h, reader, pid, root, child, item = history
    prior = audit._linked
    changed = []

    def linked(*args):
        value = prior(*args)
        if not changed:
            h.flow._bound(pid, item[0]).receive(pid, item[1], 1, "delayed", error=failure())
            changed.append(True)
        return value

    monkeypatch.setattr(audit, "_linked", linked)
    with pytest.raises(ProjectError, match="VERSION_STALE"):
        audit.inspect_history(reader, pid)
    assert changed and audit.inspect_history(reader, pid)["linked_versions"] == 2


@pytest.mark.parametrize("damage", ["duplicate", "wrong_project", "invalid_schema", "missing", "digest"])
def test_source_view_registration_is_unambiguous(history, damage):
    h, reader, pid, root, child, item = history
    with h.ws.store.engine.begin() as db:
        vid, raw = db.exec_driver_sql(
            "SELECT view_id,record FROM source_views WHERE project_id=?", (pid,)).one()
        record = json.loads(raw)
        if damage == "wrong_project":
            record["project_id"] = "prj_" + "0" * 24
        elif damage == "invalid_schema":
            record["unexpected"] = True
        raw = json.dumps(record)
        if damage == "duplicate":
            raw = '{"project_id":"ambiguous",' + raw[1:]
        if damage == "missing":
            db.exec_driver_sql("DELETE FROM source_views WHERE project_id=? AND view_id=?", (pid, vid))
        else:
            checksum = "0" * 64 if damage == "digest" else digest(record)
            db.exec_driver_sql(
                "UPDATE source_views SET record=?,sha256=? WHERE project_id=? AND view_id=?",
                (raw, checksum, pid, vid))
    report = audit.inspect_history(reader, pid)
    assert report["linked_versions"] is None
    assert report["version_issues"][0]["row"] == 1
    assert report["version_issues"][1] == dict(row=2, code="PARENT_UNVERIFIED")


@pytest.mark.parametrize("fault", ["decision", "attempt", "binary"])
@pytest.mark.parametrize("action", ["tree", "trace", "locate", "replay", "child", "fork"])
def test_ambiguous_parent_not_reused(history, fault, action):
    from packages.A.R08a.test_locate import locate

    h, reader, pid, root, child, item = history
    with h.ws.store.engine.begin() as db:
        raw = db.exec_driver_sql("SELECT record FROM iterations WHERE version_id=?", (root,)).scalar_one()
        if fault == "decision":
            broken = '{"decision":"reject",' + raw[1:]
        elif fault == "attempt":
            broken = raw.replace('"attempt_no": 1', r'"attempt\u005fno": 2, "attempt_no": 1')
        else:
            broken = raw.encode()
        assert broken != raw and json.loads(broken) == json.loads(raw)
        db.exec_driver_sql("UPDATE iterations SET record=? WHERE version_id=?", (broken, root))

    def snapshot():
        with h.ws.store.engine.connect() as db:
            return db.exec_driver_sql("SELECT * FROM iterations ORDER BY rowid").all()

    operations = {
        "tree": lambda: h.tree(pid),
        "trace": lambda: h.trace(pid, child),
        "locate": lambda: locate(h, pid, item, parent=root, decision="revise"),
        "replay": lambda: save(h, pid, item),
        "child": lambda: save(h, pid, item, root, "revise"),
        "fork": lambda: save(h, pid, item, child, "reject"),
    }
    before = snapshot()
    assert audit.inspect_history(reader, pid)["linked_versions"] is None
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        operations[action]()
    assert snapshot() == before


@pytest.mark.parametrize("change", [dict(schema=True), dict(decision="other"),
                                     dict(reason=" padded "), dict(extra="other")])
def test_noncanonical_decision_not_restored(history, change):
    h, reader, pid, root, child, item = history
    edit(h, pid, child, lambda row: row.update(change))
    with h.ws.store.engine.connect() as db:
        vid = db.exec_driver_sql("SELECT version_id FROM iterations WHERE version_id<>?", (root,)).scalar_one()
    assert audit.inspect_history(reader, pid)["linked_versions"] is None
    assert h.trace(pid, root)[0]["version_id"] == root
    for check in (lambda: h.tree(pid), lambda: h.trace(pid, vid)):
        with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
            check()


def test_reformatted_decision_is_still_valid(history):
    h, reader, pid, root, child, item = history
    with h.ws.store.engine.begin() as db:
        raw = db.exec_driver_sql("SELECT record FROM iterations WHERE version_id=?", (root,)).scalar_one()
        pretty = json.dumps(json.loads(raw), sort_keys=True, indent=2, ensure_ascii=True)
        db.exec_driver_sql("UPDATE iterations SET record=? WHERE version_id=?", (pretty, root))
    assert audit.inspect_history(reader, pid)["linked_versions"] == 2
    assert save(h, pid, item) == root
    assert [x["version_id"] for x in h.trace(pid, child)] == [root, child]


@pytest.mark.parametrize("fault", [
    "attempt_bool", "attempt_float", "flag_number", "brief_float", "seed_bool", "seed_float",
    "model_missing", "model_null", "model_revision", "extra",
])
def test_candidate_shape_before_reuse(history, fault):
    from packages.A.R08a.test_locate import locate

    h, reader, pid, root, child, item = history

    def change(row):
        node = row["candidate"]
        if fault == "attempt_bool":
            node["attempt_no"] = True
        elif fault == "attempt_float":
            node["attempt_no"] = float(node["attempt_no"])
        elif fault == "flag_number":
            node["simulated"] = 1
        elif fault == "brief_float":
            node["brief"]["version"] = float(node["brief"]["version"])
        elif fault == "seed_bool":
            node["settings"][0]["value"] = True
        elif fault == "seed_float":
            node["settings"][0]["value"] = float(node["settings"][0]["value"])
        elif fault == "model_missing":
            del node["model"]
        elif fault == "model_null":
            node["model"] = None
        elif fault == "model_revision":
            node["model"]["revision"] = False
        else:
            node["extra"] = None

    edit(h, pid, child, change)

    def snapshot():
        with h.ws.store.engine.connect() as db:
            return db.exec_driver_sql("SELECT * FROM iterations ORDER BY rowid").all()

    before = snapshot()
    with h.ws.store.engine.connect() as db:
        vid = db.exec_driver_sql("SELECT version_id FROM iterations WHERE version_id<>?", (root,)).scalar_one()
    report = audit.inspect_history(reader, pid)
    assert report["linked_versions"] is None
    assert report["version_issues"] == [dict(row=2, code="RESULT_MISMATCH")]
    assert h.trace(pid, root)[0]["version_id"] == root
    for op in (lambda: h.tree(pid), lambda: h.trace(pid, vid),
               lambda: save(h, pid, item, vid, "reject")):
        with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
            op()
    # 整数及其浮点写法可能有同一规范摘要。原决定重交及只读定位都要核对存储正文。
    if child == vid:
        with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
            locate(h, pid, item, parent=root, decision="revise")
        with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
            save(h, pid, item, root, "revise")
    assert snapshot() == before


@pytest.mark.parametrize("field,value", [
    ("seed", 1.0), ("seed", True), ("version", 1.0),
])
def test_run_inputs_require_integer_types(tmp_path, field, value):
    """版本和配置未变，任务侧也必须保留整数类型。"""
    from packages.A.R08a.test_locate import locate

    h, pid = start(tmp_path)
    parent = run(h, pid, 9)
    root = save(h, pid, parent)
    item = run(h, pid, 1, parent[2])
    child = save(h, pid, item, root, "revise")
    reader = Projects(tmp_path, read_only=True).for_owner("local")
    try:
        assert audit.inspect_history(reader, pid)["linked_versions"] == 2
        assert locate(h, pid, item, parent=root, decision="revise") == child
        with h.ws.store.engine.begin() as db:
            run_id = item[1]
            record = json.loads(db.exec_driver_sql(
                "SELECT record FROM runs WHERE project_id=? AND run_id=?", (pid, run_id)).scalar_one())
            request = record["run"]["request"]
            if field == "seed":
                request["settings"][0]["value"] = value
            else:
                request["brief"]["version"] = value
            if type(value) is float:
                assert digest(request) == record["run"]["request_sha256"]
            record["run"]["request_sha256"] = digest(request)
            assert db.exec_driver_sql(
                "UPDATE runs SET record=? WHERE project_id=? AND run_id=?",
                (json.dumps(record), pid, run_id)).rowcount == 1

        def snapshot():
            with h.ws.store.engine.connect() as db:
                return (db.exec_driver_sql("SELECT * FROM iterations ORDER BY rowid").all(),
                        db.exec_driver_sql("SELECT * FROM runs ORDER BY rowid").all())

        before = snapshot()
        report = audit.inspect_history(reader, pid)
        assert report["linked_versions"] is None
        if type(value) is float:
            assert report["version_issues"] == [dict(row=2, code="RESULT_MISMATCH")]
        for op in (lambda: h.trace(pid, child),
                   lambda: locate(h, pid, item, parent=root, decision="revise"),
                   lambda: save(h, pid, item, root, "revise"),
                   lambda: save(h, pid, item, root, "keep"),
                   lambda: save(h, pid, parent, child, "reject")):
            with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
                op()
        assert locate(h, pid, parent) == root
        assert snapshot() == before
    finally:
        reader.store.engine.dispose()
        h.ws.store.engine.dispose()


@pytest.mark.parametrize("damage", ["unknown", "blank", "format", "variant", "pending", "rejected", "same"])
def test_audit_requires_registered_source(history, monkeypatch, damage):
    """结构合法的导出记录也可能不符合图生图登记条件。"""
    from packages.A.R02b.compiler import validate

    h, reader, pid, _, _, _ = history
    with h.ws.store.engine.begin() as db:
        vid, raw = db.exec_driver_sql(
            "SELECT view_id,record FROM source_views WHERE project_id=?", (pid,)).one()
        view = json.loads(raw)
        if damage in ("blank", "format"):
            view["verification"]["registration_ref"] = " \t " if damage == "blank" else "\u200b\u2060"
        elif damage == "unknown":
            view["view_type"] = "unknown"
        elif damage == "variant":
            view["variant_id"] = "var_house0v1"
        elif damage in ("pending", "rejected"):
            view["verification"].update(status=damage, reason="视图尚不可用")
        validate(view, "source_view")
        payload = json.dumps(view, sort_keys=True, indent=2)
        assert db.exec_driver_sql(
            "UPDATE source_views SET record=?,sha256=? WHERE project_id=? AND view_id=?",
            (payload, digest(view), pid, vid)).rowcount == 1

    def no_assets(*args, **kwargs):
        pytest.fail("停写预检不应读取素材或运行生成")

    monkeypatch.setattr(h.flow.archive, "read", no_assets)
    monkeypatch.setattr(h.flow, "execute", no_assets)
    report = audit.inspect_history(reader, pid)
    with reader.store.engine.connect() as db:
        assert db.exec_driver_sql(
            "SELECT record FROM source_views WHERE project_id=? AND view_id=?", (pid, vid)).scalar_one() == payload
    if damage == "same":
        assert report["linked_versions"] == 2 and not report["version_issues"]
    else:
        assert report["linked_versions"] is None
        assert report["version_issues"] == [
            dict(row=1, code="RESULT_MISMATCH"), dict(row=2, code="PARENT_UNVERIFIED"),
        ]


@pytest.mark.parametrize("field,value", [
    ("result", True), ("result", 1.0), ("output", True), ("output", 1.0),
    ("simulated", 1), ("simulated", "false"),
])
def test_result_identity_before_version_reuse(tmp_path, field, value):
    from packages.A.R08a.test_locate import locate

    h, pid = start(tmp_path)
    parent = run(h, pid, 9)
    root = save(h, pid, parent)
    item = run(h, pid, 1, parent[2])
    child = save(h, pid, item, root, "revise")
    reader = Projects(tmp_path, read_only=True).for_owner("local")
    try:
        assert audit.inspect_history(reader, pid)["linked_versions"] == 2
        assert locate(h, pid, item, parent=root, decision="revise") == child
        with h.ws.store.engine.begin() as db:
            where = (pid, item[1])
            raw = db.exec_driver_sql(
                "SELECT record FROM runs WHERE project_id=? AND run_id=?", where).scalar_one()
            record = json.loads(raw)
            if field == "output":
                record["output"]["origin"]["attempt_no"] = value
            elif field == "result":
                record["result"]["attempt_no"] = value
            else:
                record["result"]["simulated"] = value
            changed = json.dumps(record)
            assert db.exec_driver_sql(
                "UPDATE runs SET record=? WHERE project_id=? AND run_id=?", (changed, *where)).rowcount == 1

        before = h.tree(pid)
        assert audit.inspect_history(reader, pid)["linked_versions"] is None
        for op in (lambda: h.trace(pid, child),
                   lambda: locate(h, pid, item, parent=root, decision="revise"),
                   lambda: save(h, pid, item, root, "revise"),
                   lambda: save(h, pid, item, root, "keep"),
                   lambda: save(h, pid, parent, child, "reject")):
            with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
                op()
        assert h.tree(pid) == before
        assert locate(h, pid, parent) == root
        with h.ws.store.engine.begin() as db:
            assert db.exec_driver_sql(
                "SELECT record FROM runs WHERE project_id=? AND run_id=?", where).scalar_one() == changed
            db.exec_driver_sql("UPDATE runs SET record=? WHERE project_id=? AND run_id=?", (raw, *where))
        assert locate(h, pid, item, parent=root, decision="revise") == child
        assert audit.inspect_history(reader, pid)["linked_versions"] == 2
    finally:
        reader.store.engine.dispose()
        h.ws.store.engine.dispose()

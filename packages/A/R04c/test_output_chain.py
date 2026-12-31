"""合成库的错位结果及父图读取期间的状态变化。"""
import json
from pathlib import Path

import pytest

from packages.A.R02b.compiler import digest
from packages.A.R04c.test_workflow import ProjectError, Projects, project, ready, w


def example(root, case):
    flow, pid = project(root)
    view, _, key = ready(flow, pid, case)
    record, _ = flow.submit(pid, key, "one")
    rid = record["run"]["run_id"]
    item = flow.execute(pid, key, rid, 1)
    reader = w.Workflow(Projects(root, read_only=True).for_owner("local")).archive
    return flow, reader, pid, view, item


def replace(flow, pid, item):
    with flow.archive.ws.store.engine.begin() as db:
        updated = db.exec_driver_sql("UPDATE runs SET record=? WHERE project_id=? AND run_id=?",
                                     (json.dumps(item), pid, item["run"]["run_id"]))
        assert updated.rowcount == 1


def change_view(flow, pid, view):
    view["verification"]["registered_sha256"] = "a" * 64
    with flow.archive.ws.store.engine.begin() as db:
        updated = db.exec_driver_sql(
            "UPDATE source_views SET record=?,sha256=? WHERE project_id=? AND view_id=?",
            (json.dumps(view), digest(view), pid, view["source_view_id"]))
        assert updated.rowcount == 1


@pytest.mark.parametrize("fault", [
    "project", "run", "asset", "mode", "simulated", "bool_attempt", "wrong_attempt",
    "failed", "no_result", "no_output", "output_digest", "registration", "effective",
])
def test_output_rejects_unbound_result(tmp_path, fault):
    flow, reader, pid, view, item = example(tmp_path, "RH-P")
    aid = item["output"]["asset_id"]
    result = item["result"]
    if fault == "project":
        result["project_id"] = flow.archive.ws.create("另一个")["project_id"]
    elif fault == "run":
        result["run_id"] = "run_" + "1" * 24
    elif fault == "asset":
        result["asset_id"] = view["asset_id"]
    elif fault == "mode":
        item["mode"] = "live"
    elif fault == "simulated":
        result["simulated"] = "false"
    elif fault == "bool_attempt":
        result["attempt_no"] = True
    elif fault == "wrong_attempt":
        result["attempt_no"] = 2
    elif fault == "failed":
        item["run"]["attempts"][-1]["status"] = "failed"
    elif fault == "no_result":
        item["result"] = None
    elif fault == "no_output":
        item["output"] = None
    elif fault == "output_digest":
        item["output"]["sha256"] = "f" * 64
    elif fault == "registration":
        change_view(flow, pid, view)
    else:
        item["run"]["effective_attempt_no"] = True
    replace(flow, pid, item)
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH|STATE_INCONSISTENT|DIGEST_MISMATCH"):
        reader.read(pid, aid)


@pytest.mark.parametrize("event", ["quarantine", "changed_view", "late"])
def test_output_rechecks_lineage_after_parent_read(tmp_path, monkeypatch, event):
    flow, reader, pid, view, item = example(tmp_path, "SU-O")
    aid = item["output"]["asset_id"]
    before = reader.read(pid, aid)
    hits = []
    original_read = Path.read_bytes

    def after_parent(path):
        raw = original_read(path)
        if path.name == view["asset_id"]:
            hits.append(path.name)
            if event == "changed_view":
                change_view(flow, pid, view)
            elif event == "quarantine":
                item["result"].update(status="quarantined", quarantine_reason=w.failure())
                replace(flow, pid, item)
            else:
                item["run"]["attempts"][0]["late_receipt_ids"].append("extra")
                replace(flow, pid, item)
        return raw

    monkeypatch.setattr(Path, "read_bytes", after_parent)
    if event == "late":
        assert reader.read(pid, aid) == before
    else:
        with pytest.raises(ProjectError, match="VERSION_STALE|SOURCE_MISMATCH|STATE_INCONSISTENT"):
            reader.read(pid, aid)
    assert hits == [view["asset_id"]]


@pytest.mark.parametrize("fault", ["masked_result", "masked_input", "fake_output", "fake_derived"])
def test_role_must_match_origin(tmp_path, fault):
    flow, reader, pid, view, item = example(tmp_path, "SU-P")
    original = view["asset_id"]
    output = fault in ("masked_result", "fake_output")
    aid = item["output"]["asset_id"] if output else view["normalization"]["asset_id"]
    record, _ = reader.read(pid, aid)
    if fault.startswith("masked"):
        record["role"] = "original"
        flow.archive.revoke(pid, original)
    else:
        record["origin"] = dict(type="upload", declared_source="local")
    with flow.archive.ws.store.engine.begin() as db:
        updated = db.exec_driver_sql("UPDATE assets SET record=? WHERE project_id=? AND asset_id=?",
                                     (json.dumps(record), pid, aid))
        assert updated.rowcount == 1
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH|STATE_INCONSISTENT"):
        reader.read(pid, aid)


@pytest.mark.parametrize("fault", ["missing", "blank", "collision", "late_collision", "same_attempt",
                                   "prior_success", "prior_running", "changed_prior"])
def test_winning_receipt_belongs_to_one_attempt(tmp_path, monkeypatch, fault):
    flow, pid = project(tmp_path)
    view, _, key = ready(flow, pid, "RH-O")
    record, _ = flow.submit(pid, key, "once")
    rid = record["run"]["run_id"]
    with monkeypatch.context() as patch:
        patch.setattr(w, "simulate", lambda *_: b"invalid")
        flow.execute(pid, key, rid, 1)
    flow.retry(pid, key, rid, 1)
    item = flow.execute(pid, key, rid, 2)
    reader = w.Workflow(Projects(tmp_path, read_only=True).for_owner("local")).archive
    aid = item["output"]["asset_id"]
    before = reader.read(pid, aid)
    first, winner = item["run"]["attempts"]
    if fault == "same_attempt":
        # 同一次成功回执重送只能增加迟到记录，仍可读原输出。
        flow._bound(pid, key).receive(pid, rid, 2, winner["receipt_id"], png=b"ignored")
        assert reader.read(pid, aid) == before
        return
    if fault == "changed_prior":
        # 父图读完后，仍需在同一快照内核对胜出尝试之前的状态。
        original_read = Path.read_bytes
        hits = []

        def change_prior(path):
            raw = original_read(path)
            if path.name == view["asset_id"]:
                hits.append(path.name)
                first.update(status="succeeded", error=None)
                replace(flow, pid, item)
            return raw

        monkeypatch.setattr(Path, "read_bytes", change_prior)
        with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
            reader.read(pid, aid)
        assert hits == [view["asset_id"]]
        return
    if fault in ("prior_success", "prior_running"):
        first.update(status="succeeded" if fault == "prior_success" else "running", error=None)
    elif fault == "late_collision":
        first["late_receipt_ids"].append(winner["receipt_id"])
    else:
        winner["receipt_id"] = {"missing": None, "blank": "  ", "collision": first["receipt_id"]}[fault]
    replace(flow, pid, item)
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT|SOURCE_MISMATCH"):
        reader.read(pid, aid)


@pytest.mark.parametrize("damage", ["project", "nested", "binary", "format"])
@pytest.mark.parametrize("phase", ["view", "output", "during_parent"])
def test_source_view_is_unambiguous(tmp_path, monkeypatch, damage, phase):
    flow, reader, pid, view, item = example(tmp_path, "RH-P")
    aid, vid = item["output"]["asset_id"], view["source_view_id"]
    before = reader.read(pid, aid)
    raw = json.dumps(view)
    if damage == "project":
        raw = '{"project_id":"other",' + raw[1:]
    elif damage == "nested":
        raw = raw.replace('"verification": {', r'"verification": {"stat\u0075s":"pending",', 1)
        assert json.loads(raw)["verification"]["status"] == "verified" and "pending" in raw
    elif damage == "binary":
        raw = raw.encode()
    else:
        raw = json.dumps(view, sort_keys=True, indent=2)
    assert json.loads(raw) == view
    hits = []

    def install():
        with flow.archive.ws.store.engine.begin() as db:
            assert db.exec_driver_sql(
                "UPDATE source_views SET record=? WHERE project_id=? AND view_id=?",
                (raw, pid, vid)).rowcount == 1
        hits.append(vid)

    if phase == "during_parent":
        read_bytes = Path.read_bytes

        def read_then_change(path):
            data = read_bytes(path)
            if path.name == view["asset_id"]:
                install()
            return data

        monkeypatch.setattr(Path, "read_bytes", read_then_change)
    else:
        install()

    def load():
        return reader.view(pid, vid) if phase == "view" else reader.read(pid, aid)

    if damage == "format":
        assert load() == (view if phase == "view" else before)
    else:
        with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
            load()
    assert hits == [vid]


@pytest.mark.parametrize("source", ["job", "asset", "both"])
@pytest.mark.parametrize("field", ["attempt", "flag", "width", "height", "length"])
def test_output_discrete_fields(tmp_path, source, field):
    flow, reader, pid, view, item = example(tmp_path, "RH-P")
    engine = flow.archive.ws.store.engine
    try:
        copy = item["output"]
        aid = copy["asset_id"]
        assert reader.read(pid, aid)[0] == copy
        if field in ("attempt", "flag"):
            copy["origin"]["attempt_no"] = True if field == "flag" else 1.0
        elif field == "length":
            copy["byte_length"] = float(copy["byte_length"])
        else:
            copy["pixel_size"][field] = float(copy["pixel_size"][field])
        if source in ("job", "both"):
            replace(flow, pid, item)
        if source in ("asset", "both"):
            with engine.begin() as db:
                assert db.exec_driver_sql("UPDATE assets SET record=? WHERE project_id=? AND asset_id=?",
                                          (json.dumps(copy), pid, aid)).rowcount == 1
        with pytest.raises(ProjectError):
            reader.read(pid, aid)
        assert reader.read(pid, view["asset_id"])[0]["role"] == "original"
    finally:
        reader.ws.store.engine.dispose()
        engine.dispose()


def test_archive_attempt_changed_during_parent_read(tmp_path, monkeypatch):
    flow, reader, pid, view, item = example(tmp_path, "SU-O")
    aid = item["output"]["asset_id"]
    original_read = Path.read_bytes
    engine = flow.archive.ws.store.engine
    seen = []

    def drift(path):
        data = original_read(path)
        if path.name == view["asset_id"] and not seen:
            seen.append(1)
            altered = item["output"]
            altered["origin"]["attempt_no"] = 1.0
            with engine.begin() as db:
                assert db.exec_driver_sql("UPDATE assets SET record=? WHERE project_id=? AND asset_id=?",
                                          (json.dumps(altered), pid, aid)).rowcount == 1
        return data

    try:
        monkeypatch.setattr(Path, "read_bytes", drift)
        with pytest.raises(ProjectError):
            reader.read(pid, aid)
        assert seen == [1]
    finally:
        reader.ws.store.engine.dispose()
        engine.dispose()


@pytest.mark.parametrize(("case", "damage"), [
    (case, damage)
    for case in ("RH-P", "SU-O")
    for damage in ("unknown", "pending", "rejected", "blank", "format", "same")
] + [("RH-O", "variant")])
def test_read_requires_admissible_view(tmp_path, case, damage):
    """登记与摘要一同恢复也要复查业务条件，不能只验证通用结构。"""
    from copy import deepcopy
    from packages.A.R02b.compiler import validate

    flow, reader, pid, view, item = example(tmp_path, case)
    vid, aid = view["source_view_id"], item["output"]["asset_id"]
    expected = reader.read(pid, aid)
    changed = deepcopy(view)
    if damage == "variant":
        changed["variant_id"] = "var_house0v1"
    elif damage == "unknown":
        changed["view_type"] = "unknown"
    elif damage in ("pending", "rejected"):
        changed["verification"].update(status=damage, reason="模拟复核异常")
    elif damage in ("blank", "format"):
        changed["verification"]["registration_ref"] = "   " if damage == "blank" else "\u200b\u2060"
    validate(changed, "source_view")

    def restore(value):
        with flow.archive.ws.store.engine.begin() as db:
            assert db.exec_driver_sql(
                "UPDATE source_views SET record=?,sha256=? WHERE project_id=? AND view_id=?",
                (json.dumps(value, sort_keys=True), digest(value), pid, vid)).rowcount == 1

    restore(changed)
    if damage != "same":
        with pytest.raises(ProjectError, match="^STATE_INCONSISTENT$"):
            reader.view(pid, vid)
        with pytest.raises(ProjectError, match="^STATE_INCONSISTENT$"):
            reader.read(pid, aid)
        restore(view)
    assert reader.view(pid, vid) == view
    assert reader.read(pid, aid) == expected


@pytest.mark.parametrize("case", ["RH-P", "SU-O"])
@pytest.mark.parametrize("ref", [" \t ", "\u200b", "\u3000\ufeff\u2060\t"])
def test_blank_registration_ref_writes_nothing(tmp_path, case, ref):
    from packages.A.R04c.test_workflow import stage

    flow, pid = project(tmp_path)
    original, host, meta, reg, anchors = stage(flow, pid, case)
    reg["ref"] = ref
    folder = flow.archive.ws.scope(pid, "files")
    with pytest.raises(ProjectError, match="^APPROVAL_MISSING$"):
        flow.archive.register(pid, original["asset_id"], host, meta, reg, anchors)
    assert flow.archive.list(pid) == [original]
    assert list(folder.iterdir()) == [folder / original["asset_id"]]
    with flow.archive.ws.store.engine.connect() as db:
        assert db.exec_driver_sql("SELECT COUNT(*) FROM source_views").scalar_one() == 0

"""四条自造的双来源、双投影链路，仅用于测试。"""
import importlib.util

import pytest

from packages.A.R16b.projects import Projects, ProjectError, timestamp
from packages.A.R16g.test_templates import FIELDS
from packages.B.R04a import fixtures as fx
from packages.B.R04a.test_r04a import description as rh, SIZE as RHS
from packages.B.R04b.test_r04b import description as su, SIZE as SUS
from packages.A.R04c import workflow as w


def project(root):
    store = Projects(root)
    store.migrate(extensions=w.MIGRATIONS)
    ws = store.for_owner("local")
    return w.Workflow(ws), ws.create("校样")["project_id"]


def stage(flow, pid, case):
    rhino = case.startswith("RH")
    size = RHS if rhino else SUS
    points = fx.anchors(case)
    raw = fx.png(fx.drawing(size, [a["source"] for a in points]))
    host = "rhino" if rhino else "sketchup"
    meta = rh(case) if rhino else su(case)
    if rhino:
        meta["variant_id"] = None
    meta["view_type"] = "perspective" if case.endswith("-P") else "axon"
    orig = flow.archive.add(pid, raw, "original.png", "自造图", "local-only", "2036-12-31T00:00:00Z")
    return orig, host, meta, fx.registered(raw), points


def ready(flow, pid, case):
    orig, host, meta, reg, points = stage(flow, pid, case)
    view = flow.archive.register(pid, orig["asset_id"], host, meta, reg, points)
    fields = dict(FIELDS, view=view["view_type"], projection=view["projection"])
    brief = flow.templates.save(pid, fields)["brief"]
    key = flow.configure(pid, brief["design_brief_id"], 1, view["source_view_id"], 42)
    return view, brief, key


def check_if(flow, pid, brief, view, item):
    spec = importlib.util.spec_from_file_location("check_if", fx.CONTRACTS / "check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    rows = [flow.archive.ws.open(pid), *flow.archive.list(pid), view, brief, w.capability(),
            item["run"], item["result"]]
    return check.validate(rows, timestamp())


@pytest.mark.parametrize("case", ["RH-P", "RH-O", "SU-P", "SU-O"])
def test_both_hosts(tmp_path, case):
    flow, pid = project(tmp_path)
    view, brief, key = ready(flow, pid, case)
    rec, created = flow.submit(pid, key, "one")
    assert created and rec["mode"] == "simulated"
    rid = rec["run"]["run_id"]
    result = flow.execute(pid, key, rid, 1)
    assert result["run"]["status"] == "succeeded" and result["result"]["simulated"]
    assert result["output"]["rights"]["expires_at"] == "2036-12-31T00:00:00Z"
    assert not check_if(flow, pid, brief, view, result)
    again = w.Workflow(Projects(tmp_path).for_owner("local"))
    assert again.submit(pid, key, "one") == (result, False)
    assert again.configs.load(pid, key)["request"] == result["run"]["request"]
    assert again.archive.read(pid, result["output"]["asset_id"])[1].startswith(b"\x89PNG")


@pytest.mark.parametrize("change", ["missing", "wrong", "host", "view", "variant", "timing"])
def test_registration_preconditions(tmp_path, change):
    flow, pid = project(tmp_path)
    orig, host, meta, reg, points = stage(flow, pid, "RH-P")
    if change == "missing":
        reg = None
    if change == "wrong":
        reg["sha256"] = "f"*64
    if change == "host":
        host = "unrecognized"
    if change == "view":
        meta["view_type"] = None
    if change == "variant":
        meta["variant_id"] = "var_house0v1"
    if change == "timing":
        reg["registered_at"] = "2099-01-01T00:00:00Z"
    with pytest.raises(ProjectError):
        flow.archive.register(pid, orig["asset_id"], host, meta, reg, points)
    assert flow.archive.list(pid) == [orig]


@pytest.mark.parametrize("at", ["submit", "execute", "retry", "output"])
def test_revocation(tmp_path, at, monkeypatch):
    flow, pid = project(tmp_path)
    view, brief, key = ready(flow, pid, "SU-P")
    if at != "submit":
        rec, _ = flow.submit(pid, key, "one")
        rid = rec["run"]["run_id"]
    if at == "retry":
        monkeypatch.setattr(w, "simulate", lambda *_: b"corrupt")
        assert flow.execute(pid, key, rid, 1)["run"]["status"] == "failed"
    if at == "output":
        output = flow.execute(pid, key, rid, 1)["output"]
    flow.archive.revoke(pid, view["asset_id"])
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        flow.archive.read(pid, view["normalization"]["asset_id"])
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        if at == "submit":
            flow.submit(pid, key, "one")
        elif at == "retry":
            flow.retry(pid, key, rid, 1)
        elif at == "execute":
            flow.execute(pid, key, rid, 1)
        else:
            flow.archive.read(pid, output["asset_id"])


def test_read_only_execution_stops_before_inference(tmp_path, monkeypatch):
    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, "RH-P")
    record, _ = flow.submit(pid, key, "once")
    rid = record["run"]["run_id"]
    reader = w.Workflow(Projects(tmp_path, read_only=True).for_owner("local"))
    before = reader._bound(pid, key).read(pid, rid)
    with monkeypatch.context() as patch:
        patch.setattr(w, "simulate", lambda *_: pytest.fail("只读流程不得进入推理"))
        with pytest.raises(ProjectError, match="READ_ONLY"):
            reader.execute(pid, key, rid, 1)
    assert reader._bound(pid, key).read(pid, rid) == before
    assert flow.execute(pid, key, rid, 1)["run"]["effective_attempt_no"] == 1


def test_retry_and_stale_receipt(tmp_path, monkeypatch):
    flow, pid = project(tmp_path)
    view, brief, key = ready(flow, pid, "RH-O")
    rec, _ = flow.submit(pid, key, "once")
    rid = rec["run"]["run_id"]
    with monkeypatch.context() as patch:
        patch.setattr(w, "simulate", lambda *_: b"invalid")
        failed = flow.execute(pid, key, rid, 1)
    assert failed["run"]["attempts"][0]["error"]["code"] == "ASSET_CORRUPT"
    assert failed["output"] is None
    flow.retry(pid, key, rid, 1)
    with pytest.raises(ProjectError):
        flow.execute(pid, key, rid, 1)
    good = flow.execute(pid, key, rid, 2)
    assert good["run"]["effective_attempt_no"] == 2
    late = flow._bound(pid, key).receive(pid, rid, 1, "late", png=b"bad")
    assert late["result"] == good["result"] and late["output"] == good["output"]
    assert not check_if(flow, pid, brief, view, late)


def test_cross_project_stale_key_and_changed_bytes(tmp_path):
    flow, pid = project(tmp_path)
    view, brief, key = ready(flow, pid, "RH-P")
    other = flow.archive.ws.create("其他")["project_id"]
    with pytest.raises(ProjectError):
        flow.submit(other, key, "one")
    with pytest.raises(ProjectError):
        flow.archive.view(other, view["source_view_id"])
    rec, _ = flow.submit(pid, key, "one")
    key2 = flow.configure(pid, brief["design_brief_id"], 1, view["source_view_id"], 0)
    with pytest.raises(ProjectError, match="IDEMPOTENCY_CONFLICT"):
        flow.submit(pid, key2, "one")
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
        flow.execute(pid, key2, rec["run"]["run_id"], 1)
    target = flow.archive.ws.scope(pid, "files") / view["normalization"]["asset_id"]
    target.write_bytes(b"broken")
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        flow.submit(pid, key, "two")


@pytest.mark.parametrize("case", ["RH-P", "SU-O"])
@pytest.mark.parametrize("stage", ["load", "store"])
def test_repaired_normalized_input_needs_explicit_retry(tmp_path, monkeypatch, case, stage):
    flow, pid = project(tmp_path)
    view, brief, key = ready(flow, pid, case)
    record, created = flow.submit(pid, key, "same")
    rid = record["run"]["run_id"]
    assert created
    path = flow.archive.ws.scope(pid, "files") / view["normalization"]["asset_id"]
    intact = path.read_bytes()
    broken = intact[:-1] + bytes([intact[-1] ^ 1])
    original = w.simulate
    before = set(path.parent.iterdir())

    def changed_during_computation(data, request):
        png = original(data, request)
        path.write_bytes(broken)
        return png

    with monkeypatch.context() as patch:
        if stage == "load":
            path.write_bytes(broken)
        else:
            patch.setattr(w, "simulate", changed_during_computation)
        with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
            flow.execute(pid, key, rid, 1)
    assert set(path.parent.iterdir()) == before
    jobs = w.Jobs(flow.archive.ws)
    failed = jobs.read(pid, rid)
    first = failed["run"]["attempts"][0]
    error = first["error"]
    assert error["code"] == "DIGEST_MISMATCH" and error["stage"] == stage
    assert error["retryable"] and failed["output"] is None
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        flow.retry(pid, key, rid, 1)
    assert jobs.read(pid, rid) == failed
    path.write_bytes(intact)
    reopened = w.Workflow(flow.archive.ws)
    assert reopened.submit(pid, key, "same") == (failed, False)
    other = reopened.configure(pid, brief["design_brief_id"], 1, view["source_view_id"], 77)
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
        reopened.retry(pid, other, rid, 1)
    reopened.retry(pid, key, rid, 1)
    with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
        reopened.retry(pid, key, rid, 1)
    result = reopened.execute(pid, key, rid, 2)
    assert len(jobs.list(pid)) == 1
    assert result["run"]["attempts"][0] == first
    late = reopened._bound(pid, key).receive(pid, rid, 1, "late-after-repair", png=b"invalid")
    assert late["result"] == result["result"] and late["output"] == result["output"]
    assert late["run"]["effective_attempt_no"] == 2
    assert late["run"]["attempts"][0]["late_receipt_ids"] == ["late-after-repair"]
    assert result["run"]["effective_attempt_no"] == 2
    assert not check_if(reopened, pid, brief, view, result)


@pytest.mark.parametrize("damage", ["original", "original_during_compute", "registry", "revoked", "inference"])
def test_standard_repair_does_not_override_other_failures(tmp_path, monkeypatch, damage):
    flow, pid = project(tmp_path)
    view, _, key = ready(flow, pid, "RH-P")
    saved, _ = flow.submit(pid, key, "check")
    rid = saved["run"]["run_id"]
    if damage == "registry":
        with flow.archive.ws.store.engine.begin() as db:
            db.exec_driver_sql("UPDATE source_views SET record='{}' WHERE view_id=?",
                               (view["source_view_id"],))
    elif damage == "inference":
        def fail(*args):
            raise ProjectError("DIGEST_MISMATCH")
        monkeypatch.setattr(w, "simulate", fail)
    else:
        aid = view["normalization"]["asset_id"] if damage == "revoked" else view["asset_id"]
        path = flow.archive.ws.scope(pid, "files") / aid
        intact = path.read_bytes()
        if damage == "original_during_compute":
            original = w.simulate

            def corrupt_original(data, request):
                png = original(data, request)
                path.write_bytes(b"damaged")
                return png

            monkeypatch.setattr(w, "simulate", corrupt_original)
        else:
            path.write_bytes(b"damaged")
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        flow.execute(pid, key, rid, 1)
    jobs = w.Jobs(flow.archive.ws)
    failed = jobs.read(pid, rid)
    if damage in ("original", "original_during_compute", "revoked"):
        path.write_bytes(intact)
    if damage == "revoked":
        flow.archive.revoke(pid, view["asset_id"])
    else:
        assert not failed["run"]["attempts"][0]["error"]["retryable"]
    with pytest.raises(ProjectError, match="AUTH_DENIED" if damage == "revoked" else None):
        flow.retry(pid, key, rid, 1)
    assert jobs.read(pid, rid) == failed


def test_transaction_rolls_back(tmp_path):
    from sqlalchemy.exc import IntegrityError
    flow, pid = project(tmp_path)
    orig, host, meta, reg, anchors = stage(flow, pid, "SU-O")
    with flow.archive.ws.store.engine.begin() as db:
        db.exec_driver_sql("CREATE TRIGGER fail BEFORE INSERT ON source_views "
                           "BEGIN SELECT RAISE(ABORT, 'test'); END")
    with pytest.raises(IntegrityError):
        flow.archive.register(pid, orig["asset_id"], host, meta, reg, anchors)
    assert flow.archive.list(pid) == [orig]
    folder = flow.archive.ws.scope(pid, "files")
    assert [p.name for p in folder.iterdir()] == [orig["asset_id"]]


@pytest.mark.parametrize("case,stage,code", [
    ("oom", "inference", "OUT_OF_MEMORY"),
    ("oversize", "inference", "TRANSFORM_INVALID"),
    ("input", "load", "DIGEST_MISMATCH"),
    ("write", "store", "STORAGE_FAILED"),
    ("revoke", "store", "AUTH_DENIED"),
    ("interrupt", "inference", "INTERRUPTED"),
])
def test_failure_settles_bound_attempt(tmp_path, monkeypatch, case, stage, code):
    flow, pid = project(tmp_path)
    view, brief, key = ready(flow, pid, "RH-O")
    rec, _ = flow.submit(pid, key, "j")
    rid = rec["run"]["run_id"]
    directory = flow.archive.ws.scope(pid, "files")
    before = set(directory.iterdir())
    original = w.simulate

    def compute(data, request):
        if case == "revoke":
            flow.archive.revoke(pid, view["asset_id"])
        elif case == "oom":
            raise MemoryError()
        elif case == "oversize":
            raise w.Image.DecompressionBombError()
        elif case == "interrupt":
            raise RuntimeError("private error")
        return original(data, request)

    def disk_error(*args):
        raise OSError("private path")

    with monkeypatch.context() as patch:
        patch.setattr(w, "simulate", compute)
        if case == "write":
            patch.setattr("packages.A.R16e.jobs.os.fsync", disk_error)
        if case == "input":
            (directory / view["normalization"]["asset_id"]).write_bytes(b"damaged")
        if case in ("input", "revoke"):
            with pytest.raises(ProjectError, match=code):
                flow.execute(pid, key, rid, 1)
        else:
            flow.execute(pid, key, rid, 1)
    record = w.Jobs(flow.archive.ws).read(pid, rid)
    assert record["run"]["status"] == "failed"
    assert record["output"] is record["result"] is None
    assert before == set(directory.iterdir())
    att = record["run"]["attempts"][0]
    assert att["status"] == "failed" and att["ended_at"]
    assert (att["error"]["stage"], att["error"]["code"]) == (stage, code)
    assert "private" not in att["error"]["message"]
    if case in ("input", "revoke"):
        with pytest.raises(ProjectError):
            flow.retry(pid, key, rid, 1)
    else:
        flow.retry(pid, key, rid, 1)
        assert not check_if(flow, pid, brief, view, flow.execute(pid, key, rid, 2))


def test_empty_key_and_stale_view(tmp_path):
    flow, pid = project(tmp_path)
    view, _, key = ready(flow, pid, "SU-O")
    for blank in (" ", None, "\t", "　"):
        with pytest.raises(ProjectError, match="PARAMETER_INVALID"):
            flow.submit(pid, key, blank)
    assert not w.Jobs(flow.archive.ws).list(pid)
    rec, _ = flow.submit(pid, key, "one")
    output = flow.execute(pid, key, rec["run"]["run_id"], 1)["output"]
    with flow.archive.ws.store.engine.begin() as db:
        db.exec_driver_sql("UPDATE source_views SET record='{}' WHERE view_id=?",
                           (view["source_view_id"],))
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        flow.archive.read(pid, output["asset_id"])


@pytest.mark.parametrize("problem", [KeyError, AssertionError, ArithmeticError])
def test_unexpected_executor_exception_is_settled(tmp_path, monkeypatch, problem):
    flow, pid = project(tmp_path)
    view, brief, key = ready(flow, pid, "RH-O")
    rec, _ = flow.submit(pid, key, "interrupted")
    rid = rec["run"]["run_id"]

    def interrupted(*args):
        raise problem("diagnostic_must_not_leak")

    with monkeypatch.context() as patch:
        patch.setattr(w, "simulate", interrupted)
        failed = flow.execute(pid, key, rid, 1)
    attempt = failed["run"]["attempts"][0]
    assert failed["run"]["status"] == "failed" and failed["output"] is None
    assert attempt["error"]["code"] == "INTERRUPTED" and attempt["error"]["stage"] == "inference"
    assert "diagnostic_must_not_leak" not in str(failed)
    flow.retry(pid, key, rid, 1)
    good = flow.execute(pid, key, rid, 2)
    assert good["run"]["effective_attempt_no"] == 2
    assert not check_if(flow, pid, brief, view, good)
    late = flow._bound(pid, key).receive(pid, rid, 1, "late", png=b"invalid")
    assert late["result"] == good["result"]


@pytest.mark.parametrize("role,change", [
    ("normalized", "normalized"), ("output", "normalized"), ("output", "output"),
    ("normalized", "renamed"), ("output", "unrelated"),
])
def test_source_chain_changes_during_parent_read(tmp_path, monkeypatch, role, change):
    import json
    from pathlib import Path

    flow, pid = project(tmp_path)
    view, _, key = ready(flow, pid, "SU-P" if role == "output" else "RH-O")
    orig = view["asset_id"]
    norm = view["normalization"]["asset_id"]
    aid = norm
    if role == "output":
        record, _ = flow.submit(pid, key, "read")
        result = flow.execute(pid, key, record["run"]["run_id"], 1)
        aid = result["output"]["asset_id"]
    reader = w.Workflow(Projects(tmp_path, read_only=True).for_owner("local")).archive
    expected = reader.read(pid, aid)
    unrelated = flow.archive.add(pid, expected[1], "same.png", "自制", "local")["asset_id"]
    read_bytes = Path.read_bytes
    hits = []

    def change_after_read(path):
        data = read_bytes(path)
        if path.name == orig:
            hits.append(path.name)
            if change == "renamed":
                row = dict(expected[0], filename="new.png")
                with flow.archive.ws.store.engine.begin() as db:
                    db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=?", (json.dumps(row), norm))
            else:
                target = {"normalized": norm, "output": aid, "unrelated": unrelated}[change]
                flow.archive.revoke(pid, target)
        return data

    monkeypatch.setattr(Path, "read_bytes", change_after_read)
    if change == "unrelated":
        assert reader.read(pid, aid) == expected
    else:
        with pytest.raises(ProjectError, match="VERSION_STALE" if change == "renamed" else "AUTH_DENIED"):
            reader.read(pid, aid)
    assert hits == [orig]

"""只用本机测试库、合成像素及分词和输入替身。"""
from contextlib import contextmanager
from copy import deepcopy

import pytest

from packages.A.R02b.compiler import InvalidBrief, digest
from packages.A.R16b.projects import ProjectError
from packages.A.R16e.jobs import Jobs
from packages.A.R16f import paired_inputs as pair, worker_guard
from packages.B.R05a import edge
from packages.A.R04c import sdxl_canny as cc
from packages.A.R04c.sdxl_registered import verify_registered
from packages.A.R04c.test_sdxl_canny import PATHS, control, receipt, seen, setup


def approved(tmp_path, monkeypatch, kind="RH-P", guidance=5):
    args, _, _ = setup(tmp_path, monkeypatch, kind)
    flow, pid, key = args[:3]
    args = (flow, pid, key, dict(strength=.6, guidance_scale=guidance))
    draft = cc.prepare(*args, **PATHS)
    image = cc.verify(*args, draft["draft_sha256"], **PATHS)
    monkeypatch.setattr(cc, "inspect_control", control)
    prior = cc.verify_canny(*args, draft_sha256=draft["draft_sha256"],
                            input_receipt_sha256=image["receipt_sha256"], **seen(args, 100, 200), **PATHS)
    view = flow.configs.load(pid, key)["reference"]["view"]
    original, _ = flow.archive.read(pid, view["asset_id"])
    normalized, raw = flow.archive.read(pid, view["normalization"]["asset_id"])
    ids = dict(control_id=cc.uid("ctl"), asset_id=cc.uid("ast"), created_at=cc.timestamp())
    result = edge.extract(view, original, normalized, raw, edge.PX_CANNY, ids)
    record, asset = result["control"], result["control_asset"]
    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", control)
    request = dict(record=record, asset=asset, png=result["control_png"], draft_sha256=draft["draft_sha256"],
                   canny_receipt_sha256=prior["receipt_sha256"], registration_sha256=digest([record, asset]), **PATHS)
    return args, request, draft


@pytest.mark.parametrize("kind,guidance", [("RH-P", 1), ("SU-P", 5), ("RH-O", 2), ("SU-O", 0)])
def test_registered_roundtrip(tmp_path, monkeypatch, kind, guidance):
    args, request, draft = approved(tmp_path, monkeypatch, kind, guidance)
    flow, pid, key, _ = args
    before = flow.configs.load(pid, key)
    saved = deepcopy(request)
    reply = verify_registered(*args, **request)
    assert reply == verify_registered(*args, **request)
    assert reply["receipt_sha256"] == digest({k: v for k, v in reply.items() if k != "receipt_sha256"})
    assert reply["bound_snapshot_sha256"] != draft["snapshot_sha256"]
    assert reply["inference"] is reply["executable"] is False
    assert set(reply) == {"stage", "inference", "executable", "draft_sha256", "canny_receipt_sha256",
                          "registration_sha256", "bound_snapshot_sha256", "pair_receipt_sha256", "receipt_sha256"}
    assert flow.configs.load(pid, key) == before and saved == request
    assert cc.prepare(*args, **PATHS) == draft and not Jobs(flow.archive.ws).list(pid)


def test_no_preprocessing_for_mismatched_approval(tmp_path, monkeypatch):
    args, request, _ = approved(tmp_path, monkeypatch)
    flow, pid = args[:2]

    def forbidden(**kw):
        pytest.fail("不一致的配置、回执或登记不应进入输入处理")

    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", forbidden)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", forbidden)
    for field in ("draft_sha256", "canny_receipt_sha256", "registration_sha256"):
        for value in ("0"*64, None, "bad"):
            with pytest.raises((ProjectError, InvalidBrief)):
                verify_registered(*args, **dict(request, **{field: value}))
    for change in (dict(strength=.5), dict(guidance_scale=1), dict(translation="en-1")):
        with pytest.raises((ProjectError, InvalidBrief)):
            verify_registered(*args[:3], dict(args[3], **change), **request)
    for field in ("view", "threshold", "image", "rights", "id"):
        altered = deepcopy(request)
        record, asset = altered["record"], altered["asset"]
        if field == "view":
            record["source_view_id"] = cc.uid("viw")
        elif field == "threshold":
            # 此定位点图换一组阈值仍会得到相同边缘。登记摘要更新不能替代原回执。
            record["canny"]["low_threshold"] = 50
            record["canny"]["high_threshold"] = 100
        elif field == "image":
            altered["png"] += b" "
        elif field == "rights":
            asset["rights"]["revoked_at"] = cc.timestamp()
        else:
            asset["asset_id"] = record["asset_id"] = cc.uid("ast")
        if field != "id":
            altered["registration_sha256"] = digest([record, asset])
        with pytest.raises((ProjectError, InvalidBrief)):
            verify_registered(*args, **altered)
    assert not Jobs(flow.archive.ws).list(pid)


@pytest.mark.parametrize("stage", ["control", "image"])
@pytest.mark.parametrize("change", ["current", "archive", "original", "registration", "expired"])
def test_queued_change(tmp_path, monkeypatch, stage, change):
    from datetime import datetime, timezone
    from packages.A.R16c import archive

    args, request, _ = approved(tmp_path, monkeypatch)
    flow, pid, key, _ = args
    ws = flow.archive.ws
    view = flow.configs.load(pid, key)["reference"]["view"]
    slot = worker_guard._slot
    events = []

    class Expired(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2036, 12, 31, tzinfo=timezone.utc)

    @contextmanager
    def enter():
        with slot():
            events.append("locked")
            if change == "original":
                flow.archive.revoke(pid, view["asset_id"])
            elif change == "archive":
                ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
            elif change == "registration":
                request["asset"]["rights"]["revoked_at"] = cc.timestamp()
            elif change == "expired":
                monkeypatch.setattr(archive, "datetime", Expired)
            yield

    def queued(**kw):
        def simulate(*unused):
            events.append("started")
            return (control if stage == "control" else receipt)(**kw)
        return worker_guard.invoke(simulate, None, None)

    monkeypatch.setattr(worker_guard, "_slot", enter)
    if stage == "control":
        monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", queued)
    else:
        monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", queued)
    if change == "current":
        assert verify_registered(*args, **request)["inference"] is False
        assert events == ["locked", "started"]
    else:
        with pytest.raises((ProjectError, InvalidBrief)):
            verify_registered(*args, **request)
        assert events == ["locked"]
    assert not Jobs(ws).list(pid)


def test_reject_rehashed_pair_and_late_changes(tmp_path, monkeypatch):
    args, request, _ = approved(tmp_path, monkeypatch)
    flow, pid = args[:2]
    original = pair.inspect_registered_canny
    verified = []

    def intercept(**kw):
        if not verified:
            verified.append(original(**kw))
        row = dict(verified[0])
        if field == "late":
            request["record"]["canny"]["low_threshold"] = 50
            return row
        row[field] = 0 if field == "inference" else "0"*64
        row["receipt_sha256"] = digest({k: v for k, v in row.items() if k != "receipt_sha256"})
        return row

    monkeypatch.setattr(pair, "inspect_registered_canny", intercept)
    for field in ("inputs_sha256", "snapshot_sha256", "checked_prompt_sha256", "image_receipt_sha256",
                  "control_receipt_sha256", "image_tensor_sha256", "control_tensor_sha256", "inference",
                  "extra", "late"):
        with pytest.raises(ProjectError, match="VERSION_STALE" if field == "late" else "CONTROL_MISMATCH"):
            verify_registered(*args, **request)
    assert not Jobs(flow.archive.ws).list(pid)


def test_read_only_project_and_new_thresholds(tmp_path, monkeypatch):
    from packages.A.R16b.projects import Projects
    from packages.A.R04c.workflow import Workflow

    args, request, _ = approved(tmp_path, monkeypatch)
    flow, pid, key, options = args
    rows = flow.configs.load(pid, key)
    view = rows["reference"]["view"]
    original, _ = flow.archive.read(pid, view["asset_id"])
    normalized, raw = flow.archive.read(pid, view["normalization"]["asset_id"])
    ids = dict(control_id=cc.uid("ctl"), asset_id=cc.uid("ast"), created_at=cc.timestamp())
    new = edge.extract(view, original, normalized, raw,
                       dict(edge.PX_CANNY, low_threshold=50, high_threshold=100), ids)
    assert new["control_png"] == request["png"]
    record, asset = new["control"], new["control_asset"]
    changed = dict(request, record=record, asset=asset, registration_sha256=digest([record, asset]))
    store = Projects(tmp_path, read_only=True)
    try:
        reader = Workflow(store.for_owner("local"))
        assert verify_registered(reader, pid, key, options, **request)["inference"] is False
        with pytest.raises(ProjectError, match="VERSION_STALE"):
            verify_registered(reader, pid, key, options, **changed)
        assert reader.configs.load(pid, key) == rows
        assert not Jobs(reader.archive.ws).list(pid)
    finally:
        store.engine.dispose()


@pytest.mark.parametrize("fault", ["busy", "stopped", "late_write"])
def test_no_receipt_on_interruption(tmp_path, monkeypatch, fault):
    args, request, _ = approved(tmp_path, monkeypatch)
    flow, pid = args[:2]
    ws = flow.archive.ws

    def interrupt(**kw):
        if fault == "busy":
            raise worker_guard.WorkerBusy()
        if fault == "stopped":
            raise worker_guard.WorkerStopped()
        image = receipt(**kw)
        ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
        return image

    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", interrupt)
    expected = dict(busy=worker_guard.WorkerBusy, stopped=worker_guard.WorkerStopped, late_write=InvalidBrief)
    with pytest.raises(expected[fault]):
        verify_registered(*args, **request)
    assert not Jobs(ws).list(pid)


@pytest.mark.parametrize("kind", ["image", "edge", "registered"])
@pytest.mark.parametrize("state", ["cancel", "stopped", "normal"])
def test_final_read_before_receipt(tmp_path, monkeypatch, kind, state):
    """最末次重读期间取消或停用时，三条入口都不能再返回成功回执。"""
    from functools import partial
    from threading import Event

    from packages.A.R04c import sdxl_check

    if kind == "registered":
        args, request, _ = approved(tmp_path, monkeypatch)
        run = partial(verify_registered, *args, **request)
        module, operation = pair, "inspect_registered_canny"
    else:
        args, meta, _ = setup(tmp_path, monkeypatch)
        if kind == "edge":
            monkeypatch.setattr(cc, "inspect_control", control)
            run = partial(cc.verify_canny, *args, **meta, **seen(args, 100, 200))
            module, operation = cc, "prepare"
        else:
            run = partial(sdxl_check.verify, *args, meta["draft_sha256"], **PATHS)
            module, operation = sdxl_check, "prepare"

    flow, pid = args[:2]
    cancelled = Event()
    read_completed = Event()
    final_store, method = (flow.archive, "read") if kind == "image" else (flow.configs, "load")
    earlier = getattr(module, operation)
    fetch = getattr(final_store, method)
    # 原图入口在输入检查前后各编译一次。其余两个入口只等最后一次草案或配对回执。
    remaining = 2 if kind == "image" else 1

    def mark(*a, **kw):
        nonlocal remaining
        value = earlier(*a, **kw)
        remaining -= 1
        return value

    def read_last(*a, **kw):
        value = fetch(*a, **kw)
        if remaining == 0:
            read_completed.set()
            if state == "cancel":
                cancelled.set()
            if state == "stopped":
                patch.setattr(worker_guard, "stopped", lambda: True)
        return value

    try:
        with monkeypatch.context() as patch:
            patch.setattr(module, operation, mark)
            patch.setattr(final_store, method, read_last)
            with worker_guard.cancel_on(cancelled):
                if state == "normal":
                    result = run()
                    assert result["executable"] is False and result["inference"] is False
                else:
                    error = worker_guard.WorkerBusy if state == "cancel" else worker_guard.WorkerStopped
                    with pytest.raises(error):
                        run()
            assert read_completed.is_set()
            assert worker_guard.stopped() == (state == "stopped")
        if state == "cancel":
            assert run()["executable"] is False
        assert not Jobs(flow.archive.ws).list(pid)
    finally:
        flow.archive.ws.store.engine.dispose()

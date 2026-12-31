"""仅用自造像素、真实边缘重算和离线分词/张量替身。"""
from hashlib import sha256
from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from packages.A.R02b import sdxl
from packages.A.R02b.compiler import digest
from packages.A.R04c import sdxl_canny as cc
from packages.A.R04c.test_sdxl_check import receipt
from packages.A.R04c.test_sdxl_draft import PATHS, counts
from packages.A.R04c.test_workflow import project, ready
from packages.A.R16b.projects import ProjectError
from packages.A.R16e.jobs import Jobs
from packages.A.R16f import sdxl_inputs
from packages.A.R17b.studio_edges import EdgeRequest, preview


def setup(root, monkeypatch, case="RH-P"):
    monkeypatch.setattr(sdxl, "_measure", counts)
    monkeypatch.setattr(sdxl_inputs, "inspect_inputs", receipt)
    flow, pid = project(root)
    view, _, key = ready(flow, pid, case)
    args = flow, pid, key, {"strength": .6}
    draft = cc.prepare(*args, **PATHS)
    base = cc.verify(*args, draft["draft_sha256"], **PATHS)
    meta = dict(PATHS, draft_sha256=draft["draft_sha256"], input_receipt_sha256=base["receipt_sha256"])
    return args, meta, view


def seen(args, low, high):
    flow, pid, key, _ = args

    def load(index):
        rec = flow.configs.load(pid, key)
        return rec["request"], rec["reference"]

    body = EdgeRequest(source=0, configuration=key, low=low, high=high, mode="edges")
    response = preview(flow.archive, pid, load, body)
    return dict(low=low, high=high, edge_sha256=sha256(response.body).hexdigest())


def control(**data):
    assert data["kind"] == "canny" and data["control_sha256"] == sha256(data["png"]).hexdigest()
    cfg = data["classifier_free_guidance"]
    batches = 2 if cfg else 1
    with Image.open(BytesIO(data["png"])) as im:
        plane = (np.array(im, dtype=np.float32) / 255).astype("<f2")
    # 独立夹具，不能用待验代码生成期望的配置摘要。
    model = dict(repo="diffusers/controlnet-canny-sdxl-1.0",
                 revision="eb115a19a10d14909256db740ed109532ab1483c",
                 config_sha256="81f9bfed178f666c332892cd568a78ed8918fe08aaee994d05428a75ab44f2ca",
                 declared_weight_sha256="b2e7d3921058a442cc80430d1ec8847f42599c705e2451c95e77cf4dcf8d6c25")
    return dict(stage="cpu_control_check", kind="canny", classifier_free_guidance=cfg,
                control_sha256=data["control_sha256"], inference=False, executable=False,
                model=model, guess_mode=False, shape=[batches, 3, 1024, 1024], dtype="float16",
                versions=dict(sdxl_inputs._VERSIONS),
                tensor_sha256=sha256(plane.tobytes() * (3 * batches)).hexdigest())


@pytest.mark.parametrize("case", ["RH-P", "SU-O", "RH-O", "SU-P"])
def test_pairs(tmp_path, monkeypatch, case):
    args, meta, _ = setup(tmp_path, monkeypatch, case)
    monkeypatch.setattr(cc, "inspect_control", control)
    first, second = seen(args, 100, 200), seen(args, 50, 100)
    row = cc.verify_canny(*args, **meta, **first)
    assert row == cc.verify_canny(*args, **meta, **first)
    assert row["edge_sha256"] == first["edge_sha256"] and row["edge_pixels"] > 0
    assert row["input_receipt_sha256"] == meta["input_receipt_sha256"]
    other = cc.verify_canny(*args, **meta, **second)
    assert other["receipt_sha256"] != row["receipt_sha256"]
    assert other["extraction_sha256"] != row["extraction_sha256"]
    assert row.pop("receipt_sha256") == digest(row) and not row["inference"] and not row["executable"]
    assert not Jobs(args[0].archive.ws).list(args[1])


def test_reject(tmp_path, monkeypatch):
    args, meta, _ = setup(tmp_path, monkeypatch)
    meta.update(seen(args, 100, 200))
    monkeypatch.setattr(cc, "inspect_control", lambda **_: pytest.fail("unexpected control"))
    for change in (dict(low=True), dict(high=100), dict(low=-1), dict(high=40000), dict(high=200.0),
                   dict(edge_sha256="a"*64), dict(input_receipt_sha256="b"*64), dict(draft_sha256="c"*64)):
        with pytest.raises(ProjectError):
            cc.verify_canny(*args, **(meta | change))
    with pytest.raises(ProjectError):
        cc.verify_canny(*args[:3], dict(strength=.6, steps=20), **meta)


@pytest.mark.parametrize("fault", ["revoke", "concurrent", "receipt", "kind", "stage"])
def test_changed(tmp_path, monkeypatch, fault):
    args, meta, view = setup(tmp_path, monkeypatch)
    flow, pid = args[:2]
    meta.update(seen(args, 100, 200))

    def change(**kwargs):
        out = control(**kwargs)
        if fault == "revoke":
            flow.archive.revoke(pid, view["asset_id"])
        elif fault == "concurrent":
            flow.archive.ws.create("另一项目")
        elif fault == "receipt":
            out["control_sha256"] = "0"*64
        else:
            out[fault] = "other"
        return out

    monkeypatch.setattr(cc, "inspect_control", change)
    with pytest.raises(ProjectError):
        cc.verify_canny(*args, **meta)
    assert not Jobs(flow.archive.ws).list(pid)


@pytest.mark.parametrize("fault", ["tensor", "model", "weight", "revision", "config", "batch", "layout",
                                   "type", "dtype", "guess", "version", "extra", "missing", "empty_hash", "null_hash"])
def test_wrong_control_payload(tmp_path, monkeypatch, fault):
    args, meta, _ = setup(tmp_path, monkeypatch)
    meta.update(seen(args, 100, 200))

    def changed(**kwargs):
        row = control(**kwargs)
        if fault == "tensor":
            row["tensor_sha256"] = "f" * 64
        elif fault == "model":
            row["model"]["repo"] = "other"
        elif fault == "weight":
            row["model"]["declared_weight_sha256"] = "1" * 64
        elif fault == "revision":
            row["model"]["revision"] = "1" * 40
        elif fault == "config":
            row["model"]["config_sha256"] = "1" * 64
        elif fault == "empty_hash":
            row["model"]["config_sha256"] = ""
        elif fault == "null_hash":
            row["model"]["config_sha256"] = None
        elif fault == "batch":
            row["shape"][0] = 1
        elif fault == "layout":
            row["shape"].reverse()
        elif fault == "type":
            row["shape"][0] = 2.0
        elif fault == "dtype":
            row["dtype"] = "float32"
        elif fault == "guess":
            row["guess_mode"] = 0
        elif fault == "version":
            row["versions"]["diffusers"] = "other"
        elif fault == "extra":
            row["unexpected"] = "extra"
        else:
            del row["model"]
        return row

    monkeypatch.setattr(cc, "inspect_control", changed)
    with pytest.raises(ProjectError, match="CONTROL_MISMATCH"):
        cc.verify_canny(*args, **meta)
    assert not Jobs(args[0].archive.ws).list(args[1])


@pytest.mark.parametrize("guidance,enabled", [(0, False), (1, False), (1.01, True)])
def test_control_batches(tmp_path, monkeypatch, guidance, enabled):
    args, meta, _ = setup(tmp_path, monkeypatch, "SU-O")
    opts = dict(strength=.7, steps=17, guidance_scale=guidance)
    args = (*args[:3], opts)
    draft = cc.prepare(*args, **PATHS)["draft_sha256"]
    image = cc.verify(*args, draft, **PATHS)
    meta.update(seen(args, 50, 100), draft_sha256=draft, input_receipt_sha256=image["receipt_sha256"])
    monkeypatch.setattr(cc, "inspect_control", control)
    result = cc.verify_canny(*args, **meta)
    assert image["effective_steps"] == 11 and result["classifier_free_guidance"] is enabled
    assert not Jobs(args[0].archive.ws).list(args[1])


@pytest.mark.parametrize("stage", ["image", "control"])
@pytest.mark.parametrize("target", ["original", "normalized", "ok"])
def test_queue_authorization(tmp_path, monkeypatch, stage, target):
    from contextlib import contextmanager
    from packages.A.R16f import worker_guard as guard

    args, meta, view = setup(tmp_path, monkeypatch)
    flow, pid = args[:2]
    meta.update(seen(args, 100, 200))
    slot = guard._slot
    events = []

    @contextmanager
    def acquire():
        with slot():
            if target != "ok":
                source = view if target == "original" else view["normalization"]
                flow.archive.revoke(pid, source["asset_id"])
            events.append("locked")
            yield

    def queued(**kw):
        def run(*unused):
            events.append("called")
            return (receipt if stage == "image" else control)(**kw)
        return guard.invoke(run, None, None)

    monkeypatch.setattr(guard, "_slot", acquire)
    monkeypatch.setattr(cc, "inspect_control", queued if stage == "control" else control)
    if stage == "image":
        monkeypatch.setattr(sdxl_inputs, "inspect_inputs", queued)
    if target == "ok":
        assert cc.verify_canny(*args, **meta)["inference"] is False
        assert events == ["locked", "called"]
    else:
        with pytest.raises(ProjectError):
            cc.verify_canny(*args, **meta)
        assert events == ["locked"]
    assert not Jobs(flow.archive.ws).list(pid)


@pytest.mark.parametrize("stage", ["image", "control"])
@pytest.mark.parametrize("case", ["expiry", "archive", "late_expiry", "late_archive", "active"])
def test_source_stays_authorized(tmp_path, monkeypatch, stage, case):
    from datetime import datetime, timezone
    from packages.A.R16c import archive
    from packages.A.R16f import worker_guard as guard

    args, meta, _ = setup(tmp_path, monkeypatch)
    flow, pid = args[:2]
    meta.update(seen(args, 100, 200))
    ws = flow.archive.ws
    events = []

    class Expired(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz == timezone.utc
            return cls(2036, 12, 31, tzinfo=tz)

    def change():
        if case.endswith("expiry"):
            monkeypatch.setattr(archive, "datetime", Expired)
        elif case.endswith("archive"):
            ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])

    def queued(**kw):
        def run(*unused):
            events.append(stage)
            result = (receipt if stage == "image" else control)(**kw)
            if case.startswith("late_"):
                change()
            return result

        if not case.startswith("late_"):
            change()
        return guard.invoke(run, None, None)

    monkeypatch.setattr(cc, "inspect_control", queued if stage == "control" else control)
    if stage == "image":
        monkeypatch.setattr(sdxl_inputs, "inspect_inputs", queued)
    if case == "active":
        assert cc.verify_canny(*args, **meta)["inference"] is False
    else:
        with pytest.raises(ProjectError) as err:
            cc.verify_canny(*args, **meta)
        if case.endswith("expiry"):
            assert str(err.value) == "AUTH_DENIED"
    assert events == ([stage] if case == "active" or case.startswith("late_") else [])
    assert not Jobs(ws).list(pid)


@pytest.mark.parametrize("fault", ["unreadable", "missing", "duplicate"])
def test_control_manifest_recheck(tmp_path, monkeypatch, fault):
    args, meta, _ = setup(tmp_path, monkeypatch)
    meta.update(seen(args, 100, 200))
    rows = cc.weights.files()

    def recheck():
        if fault == "unreadable":
            raise OSError("synthetic manifest read failure")
        return [] if fault == "missing" else rows + rows

    monkeypatch.setattr(cc.weights, "files", recheck)
    monkeypatch.setattr(cc, "inspect_control", lambda **_: pytest.fail("unexpected control"))
    with pytest.raises(ProjectError, match="^CONTROL_MISMATCH$") as result:
        cc.verify_canny(*args, **meta)
    assert result.value.__context__ is None
    assert not Jobs(args[0].archive.ws).list(args[1])

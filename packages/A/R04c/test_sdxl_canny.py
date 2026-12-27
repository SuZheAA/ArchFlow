"""仅用自造像素、真实边缘重算和离线分词/张量替身。"""
from hashlib import sha256

import pytest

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
    assert data["kind"] == "canny" and data["classifier_free_guidance"] is True
    assert data["control_sha256"] == sha256(data["png"]).hexdigest()
    return dict(stage="cpu_control_check", kind="canny", classifier_free_guidance=True,
                control_sha256=data["control_sha256"], inference=False, executable=False,
                tensor_sha256="2"*64)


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

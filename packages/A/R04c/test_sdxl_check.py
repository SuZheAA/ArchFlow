"""在自造项目里核对登记图、草案及输入回执。词表和 PE 用离线替身。"""
from copy import deepcopy
from hashlib import sha256

import pytest

from packages.A.R02b import sdxl
from packages.A.R02b.compiler import InvalidBrief, digest
from packages.A.R04c import sdxl_check as check
from packages.A.R04c.test_sdxl_draft import counts, PATHS
from packages.A.R04c.test_workflow import project, ready
from packages.A.R16b.projects import ProjectError
from packages.A.R16e.jobs import Jobs


def receipt(**args):
    return dict(stage="cpu_input_check", executable=False, inference=False,
                tensor_sha256="3"*64, normalized_sha256=args["normalized_sha256"], seed=42,
                requested_steps=20, effective_steps=12, classifier_free_guidance=True)


@pytest.mark.parametrize("case", ["RH-P", "SU-O", "RH-O", "SU-P"])
def test_link(tmp_path, monkeypatch, case):
    flow, pid = project(tmp_path)
    view, _, key = ready(flow, pid, case)
    opts = dict(strength=.6)
    monkeypatch.setattr(sdxl, "_measure", counts)
    plan = check.prepare(flow, pid, key, opts, **PATHS)
    original = flow.configs.load(pid, key)
    refs = original["reference"]
    calls = []

    def inspect(**kwargs):
        calls.append(True)
        assert kwargs == dict(PATHS, png=flow.archive.read(pid, view["normalization"]["asset_id"])[1],
                              normalized_sha256=refs["normalized_sha256"],
                              positive=plan["request"]["prompt"]["positive"], settings=plan["request"]["settings"])
        assert sha256(kwargs["png"]).hexdigest() == refs["normalized_sha256"]
        opts.clear()
        return receipt(**kwargs)

    monkeypatch.setattr(check.sdxl_inputs, "inspect_inputs", inspect)
    out = check.verify(flow, pid, key, opts, plan["draft_sha256"], **PATHS)
    assert calls == [True] and not out["executable"] and not out["inference"]
    assert out["draft_sha256"] == plan["draft_sha256"] and out["request_sha256"] == plan["request_sha256"]
    assert out["original_sha256"] == refs["original_sha256"] and out["effective_steps"] == 12
    assert plan["request"]["prompt"]["positive"] not in repr(out) and str(tmp_path) not in repr(out)
    assert out.pop("receipt_sha256") == digest(out)
    assert not Jobs(flow.archive.ws).list(pid) and flow.configs.load(pid, key) == original


def test_before_pe(tmp_path, monkeypatch):
    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, "SU-O")
    other = flow.archive.ws.create("另一项目")["project_id"]
    opts = dict(strength=.6)
    monkeypatch.setattr(sdxl, "_measure", counts)
    expected = check.prepare(flow, pid, key, opts, **PATHS)["draft_sha256"]
    monkeypatch.setattr(check.sdxl_inputs, "inspect_inputs", lambda **_: pytest.fail("unexpected PE"))
    for owner, fields, sha in ((pid, opts, None), (pid, opts, "a"*64), (other, opts, expected),
                               (pid, dict(opts, steps=20), expected), (pid, dict(opts, strength=.7), expected)):
        with pytest.raises(ProjectError):
            check.verify(flow, owner, key, fields, sha, **PATHS)
    with pytest.raises(InvalidBrief):
        check.verify(flow, pid, key, dict(opts, png="other"), expected, **PATHS)


@pytest.mark.parametrize("fault", ["revoke", "write", "tokens", "receipt", "seed", "inference"])
def test_in_flight(tmp_path, monkeypatch, fault):
    flow, pid = project(tmp_path)
    view, _, key = ready(flow, pid, "RH-P")
    opts = dict(strength=.6)
    monkeypatch.setattr(sdxl, "_measure", counts)
    expected = check.prepare(flow, pid, key, opts, **PATHS)["draft_sha256"]

    def change(**kwargs):
        result = receipt(**kwargs)
        if fault == "revoke":
            flow.archive.revoke(pid, view["asset_id"])
        elif fault == "write":
            flow.archive.ws.create("另一项目")
        elif fault == "tokens":
            monkeypatch.setattr(sdxl, "_measure", lambda *_: {})
        elif fault == "receipt":
            result["normalized_sha256"] = "a"*64
        elif fault == "seed":
            result["seed"] += 1
        else:
            result["inference"] = True
        return result

    monkeypatch.setattr(check.sdxl_inputs, "inspect_inputs", change)
    with pytest.raises((ProjectError, InvalidBrief)):
        check.verify(flow, pid, key, deepcopy(opts), expected, **PATHS)
    assert not Jobs(flow.archive.ws).list(pid)

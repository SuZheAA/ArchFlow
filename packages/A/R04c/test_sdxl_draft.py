"""R04c 只读预检。所有样本和分词回执均为测试替身。"""
import importlib.util
from pathlib import Path

import pytest

from packages.A.R02b import sdxl
from packages.A.R02b.compiler import InvalidBrief, digest
from packages.A.R16b.projects import ProjectError, timestamp
from packages.A.R16e.jobs import Jobs, uid
from packages.A.R04c import sdxl_draft as draft
from packages.A.R04c.test_workflow import project, ready, fx

PATHS = dict(pe_python="fixture-python", model_dir="fixture-model")


def counts(python, model, texts):
    assert (python, model) == (Path("fixture-python"), Path("fixture-model"))
    return {sub: [[49406] + [1] * n + [49407] for _ in texts]
            for sub, n in (("tokenizer", 74), ("tokenizer_2", 75))}


def check_if(flow, pid, view, brief, plan, status="draft"):
    spec = importlib.util.spec_from_file_location("check_if", fx.CONTRACTS / "check.py")
    check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(check)
    # 仅在内存中代入契约，禁止创建真实任务。
    run = dict(contract="run", contract_version="1.0", run_id=uid("run"),
               project_id=pid, idempotency_key="fixture", request=plan["request"],
               request_sha256=plan["request_sha256"], budget=None, status=status,
               attempts=[], effective_attempt_no=None, created_at=timestamp())
    return check.validate([flow.archive.ws.open(pid), *flow.archive.list(pid), view, brief,
                           plan["capability"], run], timestamp())


@pytest.mark.parametrize("case", ["RH-P", "SU-O", "RH-O", "SU-P"])
def test_draft(tmp_path, monkeypatch, case):
    monkeypatch.setattr(sdxl, "_measure", counts)
    flow, pid = project(tmp_path)
    view, brief, key = ready(flow, pid, case)
    old = flow.configs.load(pid, key)
    opts = {"strength": .6}
    plan = draft.prepare(flow, pid, key, opts, **PATHS)
    assert not check_if(flow, pid, view, brief, plan)
    assert not check_if(flow, pid, view, brief, plan, "queued")
    assert plan["stage"] == "sdxl_draft" and not plan["executable"]
    assert plan["configuration"] == key and plan["template_sha256"] == old["template_sha256"]
    assert plan["snapshot_sha256"] != plan["template_sha256"]
    assert plan["original_sha256"] == view["verification"]["registered_sha256"]
    assert plan["normalized_sha256"] == old["reference"]["normalized_sha256"]
    assert plan["draft_sha256"] == digest({k: v for k, v in plan.items() if k != "draft_sha256"})
    q = plan["request"]
    assert q["prompt"]["positive"] == old["request"]["prompt"]["positive"]
    assert [c["positive"] for c in q["prompt"]["token_checks"]] == [76, 77]
    assert [s["value"] for s in q["settings"]] == [42, 20, .6, 5]
    assert [s["source"] for s in q["settings"]] == ["explicit", "default", "explicit", "default"]
    assert q["input_asset_id"] == view["normalization"]["asset_id"]
    assert q["capability_id"] != old["request"]["capability_id"]
    assert plan == draft.prepare(flow, pid, key, opts, **PATHS)
    explicit = draft.prepare(flow, pid, key, dict(opts, steps=20), **PATHS)
    assert explicit["request_sha256"] != plan["request_sha256"]
    assert explicit["draft_sha256"] != plan["draft_sha256"]
    with pytest.raises(ProjectError):
        flow.submit(pid, plan["draft_sha256"], "not-a-config")
    assert not Jobs(flow.archive.ws).list(pid) and flow.configs.load(pid, key) == old


def test_settings_and_translation(tmp_path, monkeypatch):
    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, "SU-P")
    monkeypatch.setattr(sdxl, "_measure", lambda *_: pytest.fail("unexpected tokenizer"))
    opts = dict(strength=.5)
    for bad in (None, [], {}, *[dict(opts, **{k: v}) for k, v in (
            ("strength", True), ("strength", 0), ("strength", .049), ("strength", 1.01),
            ("strength", float("nan")), ("steps", 0), ("steps", 101), ("steps", 20.0),
            ("steps", False), ("guidance_scale", -1), ("guidance_scale", 21),
            ("guidance_scale", float("inf")), ("seed", 42), ("prompt", "inject"),
            ("model_dir", "untrusted"), ("input_asset_id", "other"), ("controls", []))]):
        with pytest.raises(InvalidBrief):
            draft.prepare(flow, pid, key, bad, **PATHS)
    for approval in (False, True):
        with pytest.raises(InvalidBrief, match="translation"):
            draft.prepare(flow, pid, key, opts, translation=dict(approved=approval, version="en-1",
                                                               zh_digest="e"*64), **PATHS)
    monkeypatch.setattr(sdxl, "_measure", counts)
    for options in (dict(strength=.05), dict(strength=1, steps=1, guidance_scale=0),
                    dict(strength=.01, steps=100, guidance_scale=20)):
        draft.prepare(flow, pid, key, options, **PATHS)


@pytest.mark.parametrize("fault", ["over", "broken", "revoke", "unrelated", "swap"])
def test_no_stale_results(tmp_path, monkeypatch, fault):
    flow, pid = project(tmp_path)
    view, _, key = ready(flow, pid, "RH-P")

    def measure(*args):
        reply = counts(*args)
        if fault == "over":
            reply["tokenizer_2"][0].insert(1, 2)
        if fault == "broken":
            del reply["tokenizer"]
        if fault == "revoke":
            flow.archive.revoke(pid, view["asset_id"])
        if fault == "unrelated":
            flow.archive.ws.create("另一项目")
        if fault == "swap":
            path = flow.archive.ws.scope(pid, "tasks") / (key + ".json")
            path.write_bytes(b"{}")
        return reply

    monkeypatch.setattr(sdxl, "_measure", measure)
    with pytest.raises(InvalidBrief if fault in ("over", "broken") else ProjectError) as exc:
        draft.prepare(flow, pid, key, dict(strength=.6), **PATHS)
    if fault == "over":
        assert "tokenizer_2" in str(exc.value) and "78" in str(exc.value)
    assert not Jobs(flow.archive.ws).list(pid)


def test_manifest(tmp_path, monkeypatch):
    original = draft.MANIFEST.read_text("utf8")
    altered = tmp_path / "models.json"
    monkeypatch.setattr(draft, "MANIFEST", altered)
    for content in (None, "[]", "?", original.replace("660c6f5b", "560c6f5b")):
        if content is not None:
            altered.write_text(content, "utf8")
        with pytest.raises(InvalidBrief, match="base_weights"):
            draft.target()


def test_english_fixture(tmp_path, monkeypatch):
    flow, pid = project(tmp_path)
    _, brief, key = ready(flow, pid, "RH-P")
    snapshot = flow.templates.load(pid, brief["design_brief_id"], 1, draft.CID)
    segments = snapshot["segments"]
    # 仅在自造用例中模拟已确认的分段记录。没有生产翻译或签收入口。
    tr = dict(version="en-1", approved=True, zh_digest=digest(segments),
              segments={s["key"]: s["key"] + "." for s in segments})
    text = " ".join(tr["segments"].values())

    def measure(py, model, texts):
        assert texts[0] == text
        return counts(py, model, texts)

    monkeypatch.setattr(sdxl, "_measure", measure)
    plan = draft.prepare(flow, pid, key, {"strength": .6}, translation=tr, **PATHS)
    result = plan["request"]["prompt"]
    assert result["positive"] == text and result["language"] == "en"
    assert result["review_text"] == snapshot["prompt"]["positive"]
    assert not Jobs(flow.archive.ws).list(pid)


def test_project_isolation(tmp_path, monkeypatch):
    flow, pid = project(tmp_path)
    _, _, key = ready(flow, pid, "RH-P")
    other = flow.archive.ws.create("另一项目")["project_id"]
    monkeypatch.setattr(sdxl, "_measure", lambda *_: pytest.fail("must not measure"))
    with pytest.raises(ProjectError):
        draft.prepare(flow, other, key, dict(strength=.6), **PATHS)
    assert not Jobs(flow.archive.ws).list(other)


@pytest.mark.parametrize("kind", ["absent", "invalid", "nested"])
def test_manifest_public_error(tmp_path, monkeypatch, kind):
    path = tmp_path / "synthetic-manifest.json"
    monkeypatch.setattr(draft, "MANIFEST", path)
    if kind == "invalid":
        path.write_text("synthetic-invalid", encoding="utf8")
    elif kind == "nested":
        path.write_text("[" * 1600 + "]" * 1600, encoding="utf8")
    with pytest.raises(InvalidBrief) as result:
        draft.target()
    assert result.value.problems == {"/base_weights": "VERSION_STALE"}
    assert result.value.__cause__ is None
    assert result.value.__context__ is None

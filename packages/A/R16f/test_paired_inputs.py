"""同一导图的两次登记不能混用快照。小型测试只使用合成材料和 CPU 返回替身。"""
from copy import deepcopy
from hashlib import sha256

import pytest
from PIL import Image

from packages.A.R02b.compiler import InvalidBrief, compile_brief, digest
from packages.A.R04c.sdxl_draft import target
from packages.A.R04c.test_sdxl_draft import counts, PATHS
from packages.A.R16e.jobs import Jobs
from packages.A.R16f import paired_inputs as pair
from packages.B.R04a import fixtures as fx
from packages.B.R05a import test_r05a as edge
from packages.B.R05b import test_r05b as depth


@pytest.fixture(scope="module", params=["canny", "depth"])
def sample(request):
    drawing = fx.drawing(depth.SIZE, [a["source"] for a in fx.anchors("RH-P")])
    source = edge.prepared(drawing)
    if request.param == "depth":
        given = depth.inputs()
        assert given["original"] == source["original"]
        result = depth.run(given)
        source.update(given)
    else:
        result = edge.run(source)
    source["original_png"] = fx.png(drawing)
    view = source["view"]
    brief = dict(contract="design_brief", contract_version="1.0", project_id=view["project_id"],
                 design_brief_id="brf_sample00001", version=1,
                 template=dict(template_id="brf_sample00002", version=1), created_at="2026-12-24T06:00:00Z",
                 source_view_id=view["source_view_id"], subject="住宅", site="空地",
                 view="perspective", projection="perspective",
                 camera=dict(mode="source", azimuth=None, elevation=None, focal35=None),
                 materials=[dict(part="墙", finish="白")], light="noon", weather="clear",
                 style="写实", preserve=[], height=None, avoid=None)
    cap = target()
    snapshot = compile_brief(brief, cap, source=view, asset_sha256=source["original"]["sha256"])
    settings = [dict(name=name, value=value, source="explicit") for name, value in
                zip(("seed", "steps", "strength", "guidance_scale"), (42, 20, .6, 5))]
    return dict(project_id=view["project_id"], capability=cap, inputs=source, snapshot=snapshot,
                settings=settings, record=result["control"], asset=result["control_asset"],
                png=result["control_png"], **PATHS)


def image(**kw):
    steps = [float(i * 50 + 1) for i in reversed(range(12))]
    return dict(stage="cpu_input_check", normalized_sha256=kw["normalized_sha256"], seed=42,
                classifier_free_guidance=True, requested_steps=20, effective_steps=12,
                configs=dict(pair.sdxl_inputs._FILES), scheduler="EulerDiscreteScheduler", timesteps=steps,
                inference=False, executable=False, versions=dict(pair.sdxl_inputs._VERSIONS), tensor_sha256="b"*64)


def control(**kw):
    ci = pair.sc.ac.ci
    kind = kw["kind"]
    revision, config = ci._PINS[kind]
    repo = f"diffusers/controlnet-{kind}-sdxl-1.0"
    weight, = (r for r in ci.weights.files() if r["repo"] == repo and r["revision"] == revision
               and r["path"] == "diffusion_pytorch_model.fp16.safetensors")
    model = dict(repo=repo, revision=revision, config_sha256=config, declared_weight_sha256=weight["sha256"])
    return dict(stage="cpu_control_check", kind=kind, control_sha256=kw["control_sha256"],
                classifier_free_guidance=True, inference=False, executable=False,
                shape=[2, 3, 1024, 1024], dtype="float16", guess_mode=False, model=model,
                versions=dict(pair.sdxl_inputs._VERSIONS), tensor_sha256="c"*64)


@pytest.fixture
def item(sample, monkeypatch):
    monkeypatch.setattr(pair.sdxl, "_measure", counts)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", image)
    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", control)
    return deepcopy(sample)


def refuse(item):
    with pytest.raises(InvalidBrief) as err:
        pair.inspect_paired_inputs(**item)
    assert set(err.value.problems) == {"/pair"}
    assert "AUTH-DEMO" not in str(err.value)


def test_settings_and_authorization_are_bound(item):
    out = pair.inspect_paired_inputs(**item)
    assert out["inference"] is out["executable"] is False
    assert out["receipt_sha256"] == digest({k: v for k, v in out.items() if k != "receipt_sha256"})
    assert item["snapshot"]["prompt"]["positive"] not in str(out)
    assert "AUTH-DEMO" not in str(out) and "fixture-" not in str(out)
    assert out == pair.inspect_paired_inputs(**deepcopy(item))
    item["settings"][1]["source"] = "default"
    changed = pair.inspect_paired_inputs(**item)
    assert changed["receipt_sha256"] != out["receipt_sha256"]
    item["inputs"]["normalized"]["rights"]["authorization_ref"] = "AUTH-DEMO-OTHER"
    assert pair.inspect_paired_inputs(**item)["receipt_sha256"] != changed["receipt_sha256"]


def test_reject_before_image_and_control(item, monkeypatch):
    def blocked(**kwargs):
        pytest.fail("输入未核对，不应进入张量处理")
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", blocked)
    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", blocked)
    for field in ("original_png", "normalized_png"):
        refuse(dict(item, inputs=item["inputs"] | {field: b"wrong"}))
    for path, key, value in [
        (["inputs", "view", "host"], "export_batch", "EXP-3"),
        (["inputs", "normalized", "origin"], "parent_asset_id", "ast_other00001"),
        (["inputs", "normalized", "origin"], "params_sha256", "a"*64),
        (["inputs", "normalized", "rights"], "local_use", "denied"),
        (["snapshot", "versions", "template"], "version", 2),
        (["snapshot", "brief"], "style", "手绘"),
        (["settings", 2], "value", 0),
    ]:
        bad = deepcopy(item)
        target_row = bad
        for part in path:
            target_row = target_row[part]
        target_row[key] = value
        refuse(bad)
    png = fx.png(Image.new("RGB", (1024, 1024), "white"))
    src = item["inputs"]
    # 换一张合法同尺寸图，同时改掉文件长度与摘要。必须从导图重算才能分辨。
    changed = src["normalized"] | dict(byte_length=len(png), sha256=sha256(png).hexdigest())
    refuse(dict(item, inputs=src | dict(normalized=changed, normalized_png=png)))


@pytest.mark.parametrize("change", [
    {"seed": 7}, {"effective_steps": 10}, {"normalized_sha256": "0"*64},
    {"classifier_free_guidance": False}, {"inference": True}, {"versions": {"test": 2}},
])
def test_crossed_receipts(item, monkeypatch, change):
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", lambda **kw: image(**kw) | change)
    refuse(item)


def test_withdrawal_during_inspection(item, monkeypatch):
    def revoked(**kw):
        item["inputs"]["normalized"]["rights"]["local_use"] = "denied"
        return control(**kw)

    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", revoked)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", lambda **kw: pytest.fail("授权变化后应停止"))
    refuse(item)


def test_wrong_normalizer_and_colliding_ids(item, monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("应在分词前拒绝来源矛盾")
    monkeypatch.setattr(pair.sdxl, "_measure", blocked)
    bad = deepcopy(item)
    bad["inputs"]["normalized"]["origin"]["tool"]["name"] = "other"
    refuse(bad)
    bad = deepcopy(item)
    other_id = bad["inputs"]["normalized"]["asset_id"]
    bad["asset"]["asset_id"] = bad["record"]["asset_id"] = other_id
    refuse(bad)
    bad = deepcopy(item)
    bad["asset"]["project_id"] = "prj_other00001"
    refuse(bad)


def test_no_receipt_after_edit(item, monkeypatch):
    def alter(**kw):
        item["snapshot"]["brief"]["version"] = 2
        return image(**kw)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", alter)
    refuse(item)


@pytest.mark.parametrize("change", [
    {"control_sha256": "0"*64}, {"kind": "other"}, {"executable": True}, {"tensor_sha256": ""},
])
def test_mismatched_condition(item, change, monkeypatch):
    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", lambda **kw: control(**kw) | change)
    refuse(item)


@pytest.mark.parametrize("field", [
    "weight", "adapter", "default", "identity", "evidence", "revision",
])
def test_recompiled_snapshot_still_needs_fixed_target(item, monkeypatch, field):
    # 即使按变化后的能力重新编译，快照自洽也不能证明它是本轮核准的目标。
    cap = item["capability"]
    if field == "weight":
        cap["base_weights"][0]["sha256"] = "a"*64
    elif field == "adapter":
        cap["adapter"]["version"] = "1.1"
    elif field == "default":
        cap["fields"][1]["default"] = 21
    elif field == "identity":
        cap["capability_id"] = "cap_other00001"
    elif field == "evidence":
        cap["evidence"]["ref"] = "另一轮测试"
    else:
        cap["model"]["revision"] = "b"*40
    src = item["inputs"]
    item["snapshot"] = compile_brief(item["snapshot"]["brief"], cap, source=src["view"],
                                     asset_sha256=src["original"]["sha256"])

    def blocked(*args, **kwargs):
        pytest.fail("未核准的能力不应进入图像重算或分词")

    monkeypatch.setattr(pair, "_normalized", blocked)
    monkeypatch.setattr(pair.sdxl, "_measure", blocked)
    refuse(item)


def test_pinned_draft_definition():
    assert digest(target()) == pair.DRAFT_CAPABILITY_SHA256


@pytest.fixture
def registered(tmp_path, monkeypatch):
    from packages.A.R04c.test_workflow import project, ready
    from packages.A.R04c.sdxl_draft import _settings
    from packages.A.R04c.workflow import Workflow
    from packages.A.R16b.projects import Projects

    flow, pid = project(tmp_path)
    view, brief, _ = ready(flow, pid, "RH-P")
    store = Projects(tmp_path, read_only=True)
    try:
        archive = Workflow(store.for_owner("local")).archive
        original, raw = archive.read(pid, view["asset_id"])
        norm, png = archive.read(pid, view["normalization"]["asset_id"])
        inputs = dict(view=view, original=original, normalized=norm, normalized_png=png)
        out = edge.run(inputs)
        cap = target()
        snapshot = compile_brief(dict(brief, source_view_id=view["source_view_id"]), cap,
                                 source=view, asset_sha256=original["sha256"])
        args = dict(project_id=pid, asset=out["control_asset"], record=out["control"],
                    png=out["control_png"], snapshot=snapshot, capability=cap,
                    settings=_settings(cap, 42, {"strength": .6}), **PATHS)
        monkeypatch.setattr(pair.sdxl, "_measure", counts)
        monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", image)
        monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", control)
        yield flow, archive, dict(inputs, original_png=raw), args
    finally:
        store.engine.dispose()
        flow.archive.ws.store.engine.dispose()


def test_registered_pair_matches_memory(registered):
    flow, archive, inputs, args = registered
    result = pair.inspect_registered_canny(archive=archive, **args)
    assert result == pair.inspect_paired_inputs(inputs=inputs, **args)
    assert not result["inference"] and not result["executable"]
    assert not Jobs(flow.archive.ws).list(args["project_id"])


@pytest.mark.parametrize("phase", ["before", "prompt", "condition", "image"])
@pytest.mark.parametrize("action", ["original", "normalized", "archive"])
def test_registered_pair_observes_other_connection(registered, monkeypatch, phase, action):
    flow, archive, inputs, args = registered
    pid = args["project_id"]
    ws = flow.archive.ws
    visited = []

    def visit(name):
        visited.append(name)
        if name == phase:
            if action == "archive":
                ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
            else:
                flow.archive.revoke(pid, inputs[action]["asset_id"])

    def wrap(name, fn):
        def worker(*a, **kw):
            result = fn(*a, **kw)
            visit(name)
            return result
        return worker

    monkeypatch.setattr(pair.sdxl, "checked_prompt", wrap("prompt", pair.sdxl.checked_prompt))
    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", wrap("condition", control))
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", wrap("image", image))
    visit("before")
    with pytest.raises(InvalidBrief) as exc:
        pair.inspect_registered_canny(archive=archive, **args)
    assert set(exc.value.problems) == {"/pair"}
    stages = ["before", "prompt", "condition", "image"]
    assert visited == stages[:stages.index(phase)+1]


def test_registered_pair_rejects_unselected_project(registered, monkeypatch):
    flow, archive, _, args = registered
    other = flow.archive.ws.create("分开的练习库")["project_id"]
    monkeypatch.setattr(pair.sdxl, "_measure", lambda *a: pytest.fail("误读了其他项目"))
    with pytest.raises(InvalidBrief):
        pair.inspect_registered_canny(archive=archive, **dict(args, project_id=other))


@pytest.mark.parametrize("issue", ["pending", "wrong_kind", "changed_file", "other_write"])
def test_registered_pair_needs_stable_archive(registered, monkeypatch, issue):
    flow, archive, inputs, args = registered
    pid = args["project_id"]
    if issue == "pending":
        view = deepcopy(inputs["view"])
        view["verification"]["status"] = "pending"
        monkeypatch.setattr(archive, "view", lambda *a: view)
    elif issue == "wrong_kind":
        args["record"]["kind"] = "depth"
    else:
        def finish(**kw):
            if issue == "other_write":
                # 同库其他提交也保守拒绝，不在旧快照上重试。
                flow.archive.ws.create("另一个项目")
            else:
                read = archive.read

                def changed(project, aid):
                    row, raw = read(project, aid)
                    return row, raw + b"x" if aid == inputs["original"]["asset_id"] else raw

                monkeypatch.setattr(archive, "read", changed)
            return image(**kw)

        monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", finish)
    if issue in ("pending", "wrong_kind"):
        monkeypatch.setattr(pair.sdxl, "_measure", lambda *a: pytest.fail("未核准的输入不能分词"))
    with pytest.raises(InvalidBrief) as exc:
        pair.inspect_registered_canny(archive=archive, **args)
    assert set(exc.value.problems) == {"/pair"}


def test_same_control_bytes_different_source_receipt(item, monkeypatch):
    # 归档和条件图不变，原图登记换版。旧的合法回执不能用在新配对上。
    captured = []
    inspect = pair.sc.inspect_source_control

    def remember(**kwargs):
        captured.append(inspect(**kwargs))
        return deepcopy(captured[-1])

    monkeypatch.setattr(pair.sc, "inspect_source_control", remember)
    first = pair.inspect_paired_inputs(**item)
    item["inputs"]["original"]["rights"]["authorization_ref"] = "AUTH-DEMO-NEW"
    second = pair.inspect_paired_inputs(**item)
    assert first["control_tensor_sha256"] == second["control_tensor_sha256"]
    a, b = captured
    assert a["source_binding_sha256"] != b["source_binding_sha256"]
    assert a["binding_sha256"] == b["binding_sha256"]

    monkeypatch.setattr(pair.sc, "inspect_source_control", lambda **kw: a)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", lambda **kw: pytest.fail("来源不符应先停止"))
    refuse(item)


@pytest.mark.parametrize("field", ["binding_sha256", "source_binding_sha256"])
@pytest.mark.parametrize("missing", [True, False])
def test_check_condition_bindings_before_image(item, monkeypatch, field, missing):
    inspect = pair.sc.inspect_source_control

    def crossed(**kwargs):
        result = inspect(**kwargs)
        if missing:
            del result[field]
        else:
            result[field] = "0"*64
        return result

    monkeypatch.setattr(pair.sc, "inspect_source_control", crossed)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", lambda **kw: pytest.fail("绑定不符应先停止"))
    refuse(item)


def test_condition_receipt_changed_during_image(item, monkeypatch):
    checked = pair.sc.inspect_source_control
    shared = {}

    def inspect(**kwargs):
        shared.update(checked(**kwargs))
        return shared

    def delayed(**kwargs):
        shared["binding_sha256"] = "0"*64
        return image(**kwargs)

    monkeypatch.setattr(pair.sc, "inspect_source_control", inspect)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", delayed)
    refuse(item)


@pytest.mark.parametrize("where", ["control", "image"])
def test_worker_stop_keeps_registered_error(registered, monkeypatch, where):
    from packages.A.R16f.worker_guard import WorkerStopped

    flow, archive, inputs, args = registered

    def stopped(**kw):
        raise WorkerStopped()

    if where == "control":
        monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", stopped)
    else:
        monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", stopped)
    with pytest.raises(WorkerStopped):
        pair.inspect_registered_canny(archive=archive, **args)
    assert not Jobs(flow.archive.ws).list(args["project_id"])


@pytest.mark.parametrize("where", ["control", "image"])
@pytest.mark.parametrize("target", ["original", "normalized"])
def test_revoked_while_waiting_for_worker(registered, monkeypatch, where, target):
    from contextlib import contextmanager
    from packages.A.R16f import worker_guard as guard

    flow, archive, inputs, args = registered
    attempts = []
    revoked = []
    slot = guard._slot

    @contextmanager
    def acquire():
        # 确定性复现另一连接在候锁期间撤权，在交还锁之前完成提交。
        with slot():
            flow.archive.revoke(args["project_id"], inputs[target]["asset_id"])
            revoked.append(target)
            yield

    def queued(**kw):
        def worker(*unused):
            attempts.append(where)
            return (control if where == "control" else image)(**kw)

        return guard.invoke(worker, None, None)

    with monkeypatch.context() as patch:
        patch.setattr(guard, "_slot", acquire)
        if where == "control":
            patch.setattr(pair.sc.ac.ci, "inspect_control", queued)
        else:
            patch.setattr(pair.sdxl_inputs, "inspect_inputs", queued)
        with pytest.raises(InvalidBrief):
            pair.inspect_registered_canny(archive=archive, **args)
    assert revoked == [target]
    assert attempts == []
    assert not Jobs(flow.archive.ws).list(args["project_id"])
    # 失败请求的项目观察连接不得泄漏给无关请求。
    assert guard.invoke(lambda *_: 1, None, None) == 1


@pytest.mark.parametrize("target", ["original", "normalized"])
def test_pair_token_dispatch_window(registered, monkeypatch, target):
    flow, archive, inputs, args = registered
    slot = pair.sdxl._tokenizer_slot
    calls = []

    class Gate:
        def acquire(self, blocking):
            assert not blocking and slot.acquire(blocking=False)
            try:
                flow.archive.revoke(args["project_id"], inputs[target]["asset_id"])
                calls.append("revoked")
            except BaseException:
                slot.release()
                raise
            return True

        def release(self):
            slot.release()

    def record(*a):
        calls.append("called")
        return counts(*a)

    monkeypatch.setattr(pair.sdxl, "_tokenizer_slot", Gate())
    monkeypatch.setattr(pair.sdxl, "_measure", record)
    with pytest.raises(InvalidBrief):
        pair.inspect_registered_canny(archive=archive, **args)
    assert calls == ["revoked"] and not slot.locked()
    assert not Jobs(flow.archive.ws).list(args["project_id"])


@pytest.mark.parametrize("state", ["busy", "stopped", "invalid"])
def test_pair_token_state(item, monkeypatch, state):
    from packages.A.R02b.compiler import TokenizerBusy, TokenizerStopped

    def blocked(*args, **kwargs):
        pytest.fail("分词未通过，不应处理张量")

    calls = []

    def measure(*args):
        calls.append(True)
        return {}

    monkeypatch.setattr(pair.sdxl, "_measure", measure)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", blocked)
    monkeypatch.setattr(pair.sc, "inspect_source_control", blocked)
    monkeypatch.setattr(pair.sdxl, "_tokenizer_stopped", state == "stopped")
    slot = pair.sdxl._tokenizer_slot
    if state == "busy":
        assert slot.acquire(blocking=False)
    try:
        with pytest.raises(InvalidBrief) as found:
            pair.inspect_paired_inputs(**item)
    finally:
        if state == "busy":
            slot.release()
    assert calls == ([True] if state == "invalid" else [])
    assert type(found.value) is {"busy": TokenizerBusy, "stopped": TokenizerStopped,
                                 "invalid": InvalidBrief}[state]
    assert set(found.value.problems) == ({"/pair"} if state == "invalid" else {"/tokenizers"})
    assert not pair.worker_guard.stopped()
    assert not slot.locked()


@pytest.mark.parametrize("first", ["pair", "preview"])
@pytest.mark.parametrize("code", [0xC0000005, -1073741819])
def test_pair_token_crash_across_entries(registered, monkeypatch, first, code):
    import subprocess
    from packages.A.R02b.compiler import TokenizerStopped

    flow, archive, inputs, args = registered
    calls = []

    def crash(*args):
        calls.append(True)
        raise subprocess.CalledProcessError(code, ["private"], output=b"private", stderr=b"private")

    def blocked(*args, **kwargs):
        pytest.fail("分词停用后不得派发张量核对")

    def preview():
        return pair.sdxl.preview_lengths(args["snapshot"], args["capability"], source=inputs["view"],
                                         asset_sha256=inputs["original"]["sha256"], **PATHS)

    def registered_pair():
        return pair.inspect_registered_canny(archive=archive, **args)

    monkeypatch.setattr(pair.sdxl, "_tokenizer_stopped", False)
    monkeypatch.setattr(pair.sdxl, "_measure", crash)
    monkeypatch.setattr(pair.sc, "inspect_source_control", blocked)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", blocked)
    entries = [registered_pair, preview] if first == "pair" else [preview, registered_pair]
    for operation in entries:
        with pytest.raises(TokenizerStopped) as stopped:
            operation()
        assert set(stopped.value.problems) == {"/tokenizers"}
        assert stopped.value.__context__ is None and "private" not in str(stopped.value)
    assert calls == [True] and not pair.sdxl._tokenizer_slot.locked()
    assert not pair.worker_guard.stopped()
    assert not Jobs(flow.archive.ws).list(args["project_id"])


def test_pair_token_busy_then_retry(registered, monkeypatch):
    from packages.A.R02b.compiler import TokenizerBusy

    flow, archive, inputs, args = registered
    calls = []

    def measure(*args):
        calls.append(True)
        return counts(*args)

    monkeypatch.setattr(pair.sdxl, "_measure", measure)
    with pair.sdxl._tokenizer_slot:
        with pytest.raises(TokenizerBusy):
            pair.inspect_registered_canny(archive=archive, **args)
    assert not calls and not pair.sdxl._tokenizer_stopped
    out = pair.inspect_registered_canny(archive=archive, **args)
    assert calls == [True] and out["inference"] is out["executable"] is False
    assert not Jobs(flow.archive.ws).list(args["project_id"])


@pytest.mark.parametrize("change", [
    {"stage": "cpu_input_check"}, {"classifier_free_guidance": 1},
    {"executable": True}, {"inference": True}, {"tensor_sha256": "not-a-digest"},
    {"versions": {}}, {"versions": {"other": "1"}},
])
def test_invalid_condition_never_starts_image(item, monkeypatch, change):
    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", lambda **kw: control(**kw) | change)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", lambda **kw: pytest.fail("条件回执不合格，不应处理原图"))
    refuse(item)


def test_two_matching_unapproved_version_maps(item, monkeypatch):
    changed = dict(pair.sdxl_inputs._VERSIONS, extra="0")
    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", lambda **kw: control(**kw) | {"versions": changed})
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", lambda **kw: image(**kw) | {"versions": changed})
    refuse(item)


def test_recheck_condition_when_image_gets_worker_slot(item, monkeypatch):
    checked = pair.sc.inspect_source_control
    shared = {}

    def inspect(**kwargs):
        shared.update(checked(**kwargs))
        return shared

    def queued(**kw):
        shared["tensor_sha256"] = "d"*64  # 格式正确，但已不是本次核对的条件回执
        pair.worker_guard.invoke(lambda *_: pytest.fail("回执变化后不应启动原图处理"), None, b"")
        return image(**kw)

    monkeypatch.setattr(pair.sc, "inspect_source_control", inspect)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", queued)
    refuse(item)


@pytest.mark.parametrize("field", [0, 1], ids=["seed", "steps"])
@pytest.mark.parametrize("where", ["token", "control", "image", "return"])
def test_integer_setting_changed_during_pair(item, monkeypatch, field, where):
    # 序列化时整数和同值小数的摘要相同，但种子、步数必须始终是整数。
    calls = []
    row = item["settings"][field]
    initial = row["value"]
    assert type(initial) is int and digest(initial) == digest(float(initial))

    def change(stage):
        if where == stage:
            row["value"] = float(initial)

    slot = pair.sdxl._tokenizer_slot

    class Gate:
        def acquire(self, blocking):
            assert not blocking
            change("token")
            return slot.acquire(blocking=False)

        def release(self):
            slot.release()

    def count(*args):
        calls.append("token")
        return counts(*args)

    def queued(stage, mock):
        def run(**kw):
            change(stage)

            def fake(*_):
                calls.append(stage)
                if stage == "image":
                    change("return")
                return mock(**kw)

            return pair.worker_guard.invoke(fake, None, b"")

        return run

    monkeypatch.setattr(pair.sdxl, "_tokenizer_slot", Gate())
    monkeypatch.setattr(pair.sdxl, "_measure", count)
    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", queued("control", control))
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", queued("image", image))
    refuse(item)
    assert type(row["value"]) is float and not slot.locked()
    stages = ["token", "control", "image", "return"]
    assert calls == stages[:stages.index(where)]


def test_real_valued_setting_keeps_integer_notation(item, monkeypatch):
    # 引导强度允许整数或小数。不能把种子、步数的类型要求扩大到所有设置。
    normal = pair.inspect_paired_inputs(**item)

    def alter(**kw):
        item["settings"][3]["value"] = 5.0
        return image(**kw)

    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", alter)
    assert pair.inspect_paired_inputs(**item) == normal


@pytest.mark.parametrize("state", ["cancel", "stopped"])
def test_registered_pair_unavailable_during_final_read(registered, monkeypatch, state):
    from threading import Event

    flow, archive, inputs, args = registered
    guard = pair.worker_guard
    event = Event()
    read = archive.read
    reads = []

    def read_and_interrupt(pid, aid):
        result = read(pid, aid)
        if aid == inputs["normalized"]["asset_id"]:
            reads.append(aid)
            if len(reads) == 2:
                if state == "cancel":
                    event.set()
                else:
                    monkeypatch.setattr(guard, "stopped", lambda: True)
        return result

    monkeypatch.setattr(archive, "read", read_and_interrupt)
    error = guard.WorkerBusy if state == "cancel" else guard.WorkerStopped
    with guard.cancel_on(event), pytest.raises(error):
        pair.inspect_registered_canny(archive=archive, **args)
    assert len(reads) == 2
    assert not Jobs(flow.archive.ws).list(args["project_id"])
    if state == "cancel":
        assert not guard.stopped()
        assert not pair.inspect_registered_canny(archive=archive, **args)["executable"]


@pytest.mark.parametrize("ref", [" ", "\t\r\n", "\u3000\u00a0", "\u200b", "\u3000\ufeff\u2060\t"])
def test_pair_needs_registration_ref_before_measure(item, monkeypatch, ref):
    item["inputs"]["view"]["verification"]["registration_ref"] = ref
    monkeypatch.setattr(pair.sdxl, "checked_prompt", lambda *a, **kw: pytest.fail("空白登记不得检查提示"))
    refuse(item)


@pytest.mark.parametrize("when", ["before", "recheck"])
@pytest.mark.parametrize("ref", ["\u3000\t", "\u200b\u2060"])
def test_registered_pair_needs_registration_ref(registered, monkeypatch, when, ref):
    flow, archive, inputs, args = registered
    view = deepcopy(inputs["view"])
    calls = []

    def read(pid, vid):
        calls.append(vid)
        if when == "before" or len(calls) > 1:
            view["verification"]["registration_ref"] = ref
        return deepcopy(view)

    monkeypatch.setattr(archive, "view", read)
    if when == "before":
        monkeypatch.setattr(archive, "read", lambda *a: pytest.fail("空白登记不得读取资产"))
    with pytest.raises(InvalidBrief) as err:
        pair.inspect_registered_canny(archive=archive, **args)
    assert set(err.value.problems) == {"/pair"}
    assert len(calls) == (1 if when == "before" else 2)
    assert not Jobs(flow.archive.ws).list(args["project_id"])


@pytest.mark.parametrize("part", ["revision", "config_sha256", "declared_weight_sha256", "repo",
                                  "guess_mode", "dtype", "shape", "batch_type", "missing"])
def test_control_declaration_before_image(item, monkeypatch, part):
    started = []

    def edited(**kw):
        result = control(**kw)
        if part in result["model"]:
            result["model"][part] = "0" * len(result["model"][part])
        elif part == "missing":
            del result["model"]
        elif part == "batch_type":
            result["shape"][0] = 2.0
        else:
            result[part] = {"shape": [1, 3, 1024, 1024], "guess_mode": 0, "dtype": "float32"}[part]
        return result

    def observe(**kw):
        started.append(True)
        return image(**kw)

    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", edited)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", observe)
    refuse(item)
    assert not started


@pytest.mark.parametrize("part", ["scheduler", "config", "order", "count", "type", "missing"])
def test_image_schedule_matches_inputs(item, monkeypatch, part):
    def edited(**kw):
        result = image(**kw)
        if part == "scheduler":
            result["scheduler"] = "other"
        elif part == "config":
            result["configs"]["model_index.json"] = "0" * 64
        elif part == "missing":
            del result["timesteps"]
        elif part == "order":
            result["timesteps"].reverse()
        elif part == "count":
            result["timesteps"].pop()
        else:
            result["timesteps"][-1] = 1
        return result

    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", edited)
    refuse(item)


def test_control_declaration_during_image(item, monkeypatch):
    inspect = pair.sc.inspect_source_control
    shared = {}

    def remember(**kw):
        shared.update(inspect(**kw))
        return shared

    def altered(**kw):
        # 数值相同，规范摘要不变。维度必须仍是整数。
        shared["shape"][0] = 2.0
        return image(**kw)

    monkeypatch.setattr(pair.sc, "inspect_source_control", remember)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", altered)
    refuse(item)


def test_unbatched_short_schedule(item, monkeypatch):
    for entry, value in zip(item["settings"], (42, 7, .5, 1)):
        entry["value"] = value

    def single(**kw):
        return dict(control(**kw), classifier_free_guidance=False, shape=[1, 3, 1024, 1024])

    def short(**kw):
        return dict(image(**kw), classifier_free_guidance=False, requested_steps=7,
                    effective_steps=3, timesteps=[285., 143., 1.])

    monkeypatch.setattr(pair.sc.ac.ci, "inspect_control", single)
    monkeypatch.setattr(pair.sdxl_inputs, "inspect_inputs", short)
    assert pair.inspect_paired_inputs(**item)["stage"] == "cpu_pair_check"

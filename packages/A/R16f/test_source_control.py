"""用 R05a、R05b 自造输入验证授权时点。预处理替身不运行模型。"""
from copy import deepcopy
from datetime import datetime, timezone
from io import BytesIO
from hashlib import sha256

import pytest
from PIL import Image

from packages.A.R02b.compiler import InvalidBrief
from packages.A.R16c import archive
from packages.A.R16f import source_control as sc
from packages.B.R05a import test_r05a as edge
from packages.B.R05b import test_r05b as depth


@pytest.fixture(scope="module", params=["canny", "depth"])
def saved(request):
    source = edge.prepared() if request.param == "canny" else depth.inputs()
    r = (edge if request.param == "canny" else depth).run(source)
    assert not r["errors"] and not r["pending"]
    return dict(project_id=source["view"]["project_id"], inputs=source, record=r["control"],
                asset=r["control_asset"], png=r["control_png"], model_dir=None, pe_python=None,
                classifier_free_guidance=True)


@pytest.fixture
def item(saved, monkeypatch):
    class Clock(datetime):
        now_day = 26

        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, cls.now_day, tzinfo=timezone.utc)

    monkeypatch.setattr(archive, "datetime", Clock)
    return deepcopy(saved)


def pe(**kw):
    return dict(executable=False, inference=False, tensor_sha256="a"*64)


def parent(item):
    return "source" if item["record"]["kind"] == "depth" else "normalized"


def test_receipt_links_inputs_and_current_authorization(item, monkeypatch):
    monkeypatch.setattr(sc.ac.ci, "inspect_control", pe)
    first = sc.inspect_source_control(**item)
    assert not first["executable"] and not first["inference"]
    assert first == sc.inspect_source_control(**deepcopy(item))
    item["inputs"]["original"]["rights"]["authorization_ref"] = "AUTH-DEMO-02"
    second = sc.inspect_source_control(**item)
    assert first["source_binding_sha256"] != second["source_binding_sha256"]
    assert first["binding_sha256"] == second["binding_sha256"]
    assert "AUTH-DEMO" not in str(first)


def refuse(item):
    with pytest.raises(InvalidBrief) as err:
        sc.inspect_source_control(**item)
    assert set(err.value.problems) == {"/control"}
    assert "AUTH-DEMO" not in str(err.value)


def blocked(**kw):
    pytest.fail("不应进入预处理")


@pytest.mark.parametrize("role", ["original", "parent", "control"])
@pytest.mark.parametrize("field", ["expires_at", "revoked_at"])
def test_current_rights_before_recompute(item, role, field, monkeypatch):
    def stop(*args):
        pytest.fail("不应重算来源")
    monkeypatch.setattr(sc, "_recompute", stop)
    monkeypatch.setattr(sc.ac.ci, "inspect_control", blocked)
    target = item["asset"] if role == "control" else item["inputs"][parent(item) if role == "parent" else role]
    target["rights"][field] = "2026-12-25T00:00:00Z"
    refuse(item)


@pytest.mark.parametrize("phase", ["recompute", "preprocess"])
def test_expiry_during_work(item, phase, monkeypatch):
    item["inputs"][parent(item)]["rights"]["expires_at"] = "2026-12-27T00:00:00Z"
    original = sc._recompute

    def finish(*args, **kw):
        archive.datetime.now_day = 27
        return original(*args) if phase == "recompute" else pe(**kw)

    if phase == "recompute":
        monkeypatch.setattr(sc, "_recompute", finish)
        monkeypatch.setattr(sc.ac.ci, "inspect_control", blocked)
    else:
        monkeypatch.setattr(sc.ac.ci, "inspect_control", finish)
    refuse(item)


def test_input_swap_while_waiting(item, monkeypatch):
    def swap(**kw):
        item["inputs"]["original"]["rights"]["authorization_ref"] = "AUTH-DEMO-03"
        return pe(**kw)
    monkeypatch.setattr(sc.ac.ci, "inspect_control", swap)
    refuse(item)


def test_recompute_and_refuse(item, monkeypatch):
    monkeypatch.setattr(sc.ac.ci, "inspect_control", blocked)
    src = item["inputs"]
    raw = "raw" if parent(item) == "source" else "normalized_png"
    refuse(dict(item, inputs=src | {raw: src[raw] + b"x"}))
    refuse(dict(item, inputs=src | {"unexpected": True}))
    refuse(dict(item, project_id="prj_other00000001"))
    changed = deepcopy(item)
    changed["asset"]["origin"]["tool"]["version"] = "20.0"
    changed["record"]["processor"]["version"] = "20.0"
    refuse(changed)
    with Image.open(BytesIO(item["png"])) as im:
        pixel = (512, 512)
        im.putpixel(pixel, 255 - im.getpixel(pixel))
        data = BytesIO()
        im.save(data, "PNG")
    png = data.getvalue()
    refuse(dict(item, png=png, asset=item["asset"] | dict(sha256=sha256(png).hexdigest(), byte_length=len(png))))
    if parent(item) == "source":
        refuse(dict(item, inputs=src | dict(probes=[])))
        refuse(dict(item, inputs=src | dict(registration=None)))



@pytest.mark.parametrize("field,value", [
    ("media_type", "image/jpeg"), ("exif_orientation", 1), ("pixel_size", {"width": 12, "height": 10}),
])
def test_parent_file_metadata(item, monkeypatch, field, value):
    monkeypatch.setattr(sc.ac.ci, "inspect_control", blocked)
    item["inputs"][parent(item)][field] = value
    refuse(item)


def test_source_rejects_other_archive_receipt(item, monkeypatch):
    monkeypatch.setattr(sc.ac.ci, "inspect_control", pe)
    archive_check = sc.ac.inspect_archived_control

    def crossed(**kwargs):
        other = deepcopy(kwargs)
        other["asset"]["rights"]["authorization_ref"] = "AUTH-DEMO-OTHER"
        return archive_check(**other)

    monkeypatch.setattr(sc.ac, "inspect_archived_control", crossed)
    refuse(item)


@pytest.mark.parametrize("direct", [False, True], ids=["source", "archive"])
@pytest.mark.parametrize("change", ["same", "outer", "revoke", "expire", "record"])
def test_recheck_at_control_slot(item, monkeypatch, direct, change):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    guard = sc.worker_guard
    queued = Event()
    started = []
    outer_checks = []
    control = item["asset"]
    live = control if direct else item["inputs"][parent(item)]
    if change == "expire":
        live["rights"]["expires_at"] = "2026-12-27T00:00:00Z"

    if direct:
        fresh = sc._recompute(item["inputs"], item["record"], control, item["png"])
        kwargs = {k: v for k, v in item.items() if k != "inputs"}
        kwargs.update(view=item["inputs"]["view"], mask_png=fresh["mask_png"], params=fresh["params"])
        inspect = sc.ac.inspect_archived_control
    else:
        kwargs, inspect = item, sc.inspect_source_control

    def fake(**kw):
        def worker(*_):
            started.append(kw["kind"])
            return pe(**kw)

        queued.set()
        return guard.invoke(worker, None, None)

    def verify_project():
        outer_checks.append(True)
        if change == "outer":
            raise ValueError("project closed")

    def request():
        with guard.recheck_before_start(verify_project):
            return inspect(**kwargs)

    monkeypatch.setattr(sc.ac.ci, "inspect_control", fake)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with guard._lock:
            result = pool.submit(request)
            assert queued.wait(timeout=8)
            if change == "revoke":
                live["rights"]["revoked_at"] = "2026-12-25T00:00:00Z"
            elif change == "expire":
                archive.datetime.now_day = 27
            elif change == "record":
                item["record"]["input_asset_id"] = "ast_other00000001"
        if change == "same":
            assert result.result(timeout=8)["executable"] is False
            assert started == [item["record"]["kind"]]
        else:
            with pytest.raises(InvalidBrief) as error:
                result.result(timeout=8)
            assert set(error.value.problems) == {"/control"}
            assert started == []
        assert outer_checks == [True]
        # 同一线程后续任务不继承前一个请求的授权或拒绝结果。
        assert pool.submit(guard.invoke, lambda *_: "clean", None, None).result(timeout=8) == "clean"
        assert outer_checks == [True]


@pytest.mark.parametrize("ref", [" ", "\t\r\n", "\u3000\u00a0", "\u200b", "\u3000\ufeff\u2060\t"])
def test_recompute_needs_registration_ref(item, monkeypatch, ref):
    item["inputs"]["view"]["verification"]["registration_ref"] = ref
    monkeypatch.setattr(sc, "_recompute", lambda *a: pytest.fail("空白登记不得重算条件"))
    with pytest.raises(InvalidBrief) as err:
        sc.inspect_source_control(**item)
    assert set(err.value.problems) == {"/control"}

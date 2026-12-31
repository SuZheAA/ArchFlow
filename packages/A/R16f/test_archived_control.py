"""只使用 R05a 和 R05b 的自造输入，不连接模型服务。"""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO

import pytest
from PIL import Image

from packages.A.R02b.compiler import InvalidBrief, digest
from packages.A.R16f import archived_control as ac
from packages.B.R05a import test_r05a as edge
from packages.B.R05b import test_r05b as depth


@pytest.fixture(scope="module", params=["canny", "depth"])
def sample(request):
    given = edge.prepared() if request.param == "canny" else depth.inputs()
    r = (edge if request.param == "canny" else depth).run(given)
    assert not r["errors"] and not r["pending"]
    return dict(project_id=given["view"]["project_id"], view=given["view"], record=r["control"],
                asset=r["control_asset"], params=r["params"], png=r["control_png"], mask_png=r["mask_png"],
                model_dir=None, pe_python=None, classifier_free_guidance=True)


def repack(item, **kw):
    with Image.open(BytesIO(item["png"])) as im:
        out = BytesIO()
        im.save(out, "PNG", compress_level=0, **kw)
    item["png"] = out.getvalue()
    item["asset"].update(sha256=sha256(item["png"]).hexdigest(), byte_length=len(item["png"]))


def test_repack_and_bind(sample, monkeypatch):
    def mock(**p):
        assert p["kind"] == sample["record"]["kind"] and p["classifier_free_guidance"]
        assert sha256(p["png"]).hexdigest() == p["control_sha256"]
        return dict(inference=False, executable=False, tensor_sha256="a"*64)
    monkeypatch.setattr(ac.ci, "inspect_control", mock)
    first = ac.inspect_archived_control(**sample)
    assert first["valid_pixels"] > 0 and not first["inference"] and not first["executable"]
    assert first["mask_pixels_sha256"] == sample["params"]["mask_pixels_sha256"]
    assert first["binding_sha256"] == digest([sample[k] for k in ("view", "record", "asset")])
    changed = deepcopy(sample)
    repack(changed)
    assert changed["png"] != sample["png"]
    second = ac.inspect_archived_control(**changed)
    assert second["binding_sha256"] != first["binding_sha256"]
    assert second["valid_pixels"] == first["valid_pixels"]


def test_conflicts_stop_before_preprocessing(sample, monkeypatch):
    monkeypatch.setattr(ac.ci, "inspect_control", lambda **_: pytest.fail("不得进入预处理"))
    def reject(item):
        with pytest.raises(InvalidBrief) as err:
            ac.inspect_archived_control(**item)
        assert set(err.value.problems) == {"/control"} and "private" not in str(err.value)
    for change in (dict(byte_length=len(sample["png"])+1), dict(media_type="image/jpeg"),
                   dict(exif_orientation=6), dict(project_id="prj_other00000001"),
                   dict(pixel_size=dict(width=1024, height=1023)), dict(sha256="0"*64),
                   dict(asset_id="ast_other00000001"), {"private": "private"}):
        reject(dict(sample, asset=sample["asset"] | change))
    for key, value in [("revoked_at", "2026-01-01T00:00:00Z"), ("expires_at", "2025-01-01T00:00:00Z")]:
        changed = deepcopy(sample)
        changed["asset"]["rights"][key] = value
        reject(changed)
    reject(dict(sample, project_id="prj_other00000001"))
    reject(dict(sample, params=sample["params"] | dict(mask_pixels_sha256="0"*64)))
    reject(dict(sample, mask_png=sample["png"]))
    reject(dict(sample, record=sample["record"] | dict(source_view_id="viw_other00000001")))
    changed = deepcopy(sample)
    repack(changed)
    changed["asset"]["byte_length"] = sample["asset"]["byte_length"]
    reject(changed)
    exif = Image.Exif()
    exif[274] = 6
    changed = deepcopy(sample)
    repack(changed, exif=exif)
    reject(changed)
    with Image.open(BytesIO(sample["mask_png"])) as mask:
        out = BytesIO()
        mask.save(out, "PNG", exif=exif)
    reject(dict(sample, mask_png=out.getvalue()))


def test_recheck_after_return(sample, monkeypatch):
    item = deepcopy(sample)
    def mutate(**kwargs):
        item["asset"]["rights"]["revoked_at"] = "2026-01-01T00:00:00Z"
        return dict(inference=False, executable=False)
    monkeypatch.setattr(ac.ci, "inspect_control", mutate)
    with pytest.raises(InvalidBrief):
        ac.inspect_archived_control(**item)


@pytest.mark.parametrize("ref", [" ", "\t\r\n", "\u3000\u00a0", "\u200b", "\u3000\ufeff\u2060\t"])
def test_archived_control_needs_registration_ref(sample, monkeypatch, ref):
    item = deepcopy(sample)
    item["view"]["verification"]["registration_ref"] = ref
    monkeypatch.setattr(ac.ci, "inspect_control", lambda **kw: pytest.fail("空白登记不得预处理"))
    with pytest.raises(InvalidBrief) as err:
        ac.inspect_archived_control(**item)
    assert set(err.value.problems) == {"/control"}

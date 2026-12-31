"""CI 仅验证输入门禁与回执交叉核对，不依赖 PE 或权重。"""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
from PIL import Image
import pytest

from packages.A.R02b.compiler import InvalidBrief
from packages.A.R16f import sdxl_inputs as check


def image(mode="RGB", size=1024, **kw):
    out = BytesIO()
    im = Image.new("RGB", (size, size), (0, 255, 0))
    im.putpixel((5, 4), (255, 0, 255))
    im.convert(mode).save(out, "PNG", **kw)
    return out.getvalue()


@pytest.fixture
def case(monkeypatch, tmp_path):
    png = image()
    settings = [dict(name=n, value=v, source=s) for n, v, s in (
        ("seed", 1, "explicit"), ("steps", 20, "default"),
        ("strength", .6, "explicit"), ("guidance_scale", 5, "default"))]
    for name in check._FILES:
        f = tmp_path / name
        f.parent.mkdir(exist_ok=True)
        f.write_bytes(b"{}")
    monkeypatch.setattr(check, "_FILES", dict.fromkeys(check._FILES, sha256(b"{}").hexdigest()))
    return dict(pe_python=sys.executable, model_dir=tmp_path.resolve(), png=png,
                normalized_sha256=sha256(png).hexdigest(), positive="私有文字", settings=settings)


def reply(python, packet):
    assert Path(sys.executable) == python
    assert json.loads(packet)["positive"] == "私有文字"
    planes = np.full((3, 1024, 1024), -1, dtype="<f4")
    planes[1] = 1
    planes[:, 4, 5] *= -1
    return dict(binding=sha256(packet).hexdigest(), seed=1, timesteps=list(map(float, range(551, 0, -50))),
                tensor=sha256(planes.tobytes()).hexdigest())


def test_packet(case, monkeypatch):
    def isolated(cmd, **kw):
        env = kw["env"]
        assert "-I" in cmd and kw["check"] and kw["timeout"] == 90
        assert env["CUDA_VISIBLE_DEVICES"] == "-1" and env["HF_HUB_OFFLINE"] == "1"
        assert env["HF_HOME"] == kw["cwd"] and "PRIVATE_MARK" not in env
        assert "私有文字" not in repr(cmd)
        return subprocess.CompletedProcess(cmd, 0, json.dumps(reply(Path(cmd[0]), kw["input"])))
    monkeypatch.setenv("PRIVATE_MARK", "private")
    monkeypatch.setattr(subprocess, "run", isolated)
    result = check.inspect_inputs(**case)
    assert result["effective_steps"] == 12 and result["classifier_free_guidance"]
    assert not result["executable"] and not result["inference"]
    assert "私有文字" not in repr(result) and str(case["model_dir"]) not in repr(result)


@pytest.mark.parametrize("change", [
    {"seed": True}, {"binding": ""}, {"tensor": "0"*64}, {"extra": 1}, {"timesteps": [1.0]},
    {"timesteps": list(range(551, 0, -50))}, {}, None,
])
def test_mismatch(case, monkeypatch, change):
    def bad(*args):
        if change is None:
            raise subprocess.TimeoutExpired("私有文字", 90)
        return reply(*args) | change if change else {}
    monkeypatch.setattr(check, "_invoke", bad)
    with pytest.raises(InvalidBrief) as err:
        check.inspect_inputs(**case)
    assert "私有文字" not in str(err.value)


@pytest.mark.parametrize("arg", [dict(mode="RGBA"), dict(size=512), dict(transparency=(0, 255, 0))])
def test_no_conversion(case, monkeypatch, arg):
    case["png"] = image(**arg)
    case["normalized_sha256"] = sha256(case["png"]).hexdigest()
    monkeypatch.setattr(check, "_invoke", lambda *_: pytest.fail("unexpected invocation"))
    with pytest.raises(InvalidBrief):
        check.inspect_inputs(**case)


@pytest.mark.parametrize("field,value", [(0, True), (0, -1), (0, 2**32), (1, 20.0), (1, 21),
                                          (2, .049), (2, float("nan")), (3, 1), (3, False)])
def test_reject_setting(case, field, value):
    case["settings"][field]["value"] = value
    with pytest.raises(ValueError):
        check._params(case["settings"])


def test_boundaries(case):
    rows = case["settings"]
    for row, val in zip(rows, (2**32-1, 100, .01, 0)):
        row.update(source="explicit", value=val)
    assert check._params(rows)["guidance_scale"] == 0
    with pytest.raises(ValueError):
        check._params(rows[::-1])


@pytest.mark.parametrize("when", ["before", "after", "png", "missing"])
def test_drift(case, monkeypatch, when):
    f = case["model_dir"] / "model_index.json"
    if when == "before":
        f.write_bytes(b"[]")
    if when == "png":
        case["normalized_sha256"] = "e"*64
    if when == "missing":
        f.unlink()

    def drift(*args):
        assert when == "after"
        f.write_bytes(b"[]")
        return reply(*args)
    monkeypatch.setattr(check, "_invoke", drift)
    with pytest.raises(InvalidBrief):
        check.inspect_inputs(**case)


def test_corrupt_idat_length(case, monkeypatch):
    raw = case["png"]
    offset = raw.index(b"IDAT") - 4
    case["png"] = raw[:offset] + b"\0"*4 + raw[offset+4:]
    case["normalized_sha256"] = sha256(case["png"]).hexdigest()
    monkeypatch.setattr(check, "_invoke", lambda *_: pytest.fail("unexpected invocation"))
    with pytest.raises(InvalidBrief) as err:
        check.inspect_inputs(**case)
    assert set(err.value.problems) == {"/inputs"} and "私有文字" not in str(err.value)


def test_empty_color_chunk(case, monkeypatch):
    from zlib import crc32
    raw = case["png"]
    pos = raw.rindex(b"IEND") - 4
    chunk = bytes(4) + b"iCCP" + crc32(b"iCCP").to_bytes(4, "big")
    case["png"] = raw[:pos] + chunk + raw[pos:]
    case["normalized_sha256"] = sha256(case["png"]).hexdigest()
    monkeypatch.setattr(check, "_invoke", lambda *_: pytest.fail("unexpected invocation"))
    with pytest.raises(InvalidBrief) as err:
        check.inspect_inputs(**case)
    assert set(err.value.problems) == {"/inputs"}

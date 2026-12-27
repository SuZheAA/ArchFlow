"""只用自造像素与回执。CI 不装推理库，不访问真实模型文件。"""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess

import numpy as np
import pytest
from PIL import Image

from packages.A.R02b.compiler import InvalidBrief
from packages.A.R16f import control_inputs as ci


def encode(value=255, mode="L", side=1024, **kwargs):
    im = Image.new("L", (side, side))
    im.putpixel((9, 17), value)
    out = BytesIO()
    im.convert(mode).save(out, "PNG", **kwargs)
    return out.getvalue()


def image(**kw):
    png = encode(**kw)
    return dict(png=png, control_sha256=sha256(png).hexdigest())


@pytest.fixture
def args(monkeypatch, tmp_path):
    base = tmp_path.resolve() / "stable-diffusion-xl-base-1.0"
    base.mkdir()
    files = []
    for kind, (rev, _) in ci._PINS.items():
        repo = "diffusers/controlnet-" + kind + "-sdxl-1.0"
        path = base.parent / repo.split("/")[1] / "config.json"
        path.parent.mkdir()
        path.write_bytes(b"{}")
        files.extend([dict(repo=repo, revision=rev, path="config.json", bytes=2),
                      dict(repo=repo, revision=rev, path="diffusion_pytorch_model.fp16.safetensors",
                           sha256="a"*64)])
        monkeypatch.setitem(ci._PINS, kind, (rev, sha256(b"{}").hexdigest()))
    monkeypatch.setattr(ci.weights, "files", lambda: files)
    return dict(pe_python=Path("fixture"), model_dir=base, classifier_free_guidance=False,
                kind="canny", **image())


def test_declarations():
    rows = ci.weights.files()
    for kind, (revision, _) in ci._PINS.items():
        names = [r["path"] for r in rows if r["repo"] == "diffusers/controlnet-" + kind + "-sdxl-1.0"
                 and r["revision"] == revision]
        assert names.count("config.json") == names.count("diffusion_pytorch_model.fp16.safetensors") == 1


def reply(py, packet):
    assert py == Path("fixture")
    data = json.loads(packet)
    kind = data["model"]["repo"].split("-")[1]
    shape = [2 if data["cfg"] else 1, 3, 1024, 1024]
    tensor = np.zeros(shape, dtype="<f2")
    tensor[:, :, 17, 9] = 1 if kind == "canny" else 64 / 255
    return dict(binding=sha256(packet).hexdigest(), shape=shape, tensor=sha256(tensor.tobytes()).hexdigest())


@pytest.mark.parametrize("kind", ["depth", "canny"])
@pytest.mark.parametrize("cfg", [True, False])
def test_channels(monkeypatch, args, kind, cfg):
    monkeypatch.setattr(ci.base, "_invoke", reply)
    args.update(kind=kind, classifier_free_guidance=cfg, **image(value=64 if kind == "depth" else 255))
    out = ci.inspect_control(**args)
    assert out["stage"] == "cpu_control_check" and not out["executable"] and not out["inference"]
    assert out["shape"] == [1 + cfg, 3, 1024, 1024] and out["kind"] == kind
    assert out["control_sha256"] == args["control_sha256"] and out["guess_mode"] is False
    assert str(args["model_dir"]) not in repr(out)


@pytest.mark.parametrize("bad", [dict(kind="edge"), dict(kind=[]), dict(classifier_free_guidance=1),
                                 dict(control_sha256="0"*64), image(value=127), image(mode="RGB"),
                                 image(side=512), image(transparency=0)])
def test_before_pe(monkeypatch, args, bad):
    monkeypatch.setattr(ci.base, "_invoke", lambda *_: pytest.fail("unexpected PE"))
    with pytest.raises(InvalidBrief):
        ci.inspect_control(**(args | bad))


@pytest.mark.parametrize("fault", ["missing", "before", "after", "shape", "binding", "tensor", "timeout"])
def test_no_false_success(monkeypatch, args, fault):
    path = args["model_dir"].parent / "controlnet-canny-sdxl-1.0" / "config.json"
    if fault == "before":
        path.write_bytes(b"[]")
    if fault == "missing":
        path.unlink()

    def broken(py, packet):
        assert fault not in ("missing", "before")
        out = reply(py, packet)
        if fault == "after":
            path.write_bytes(b"[]")
        elif fault == "timeout":
            raise subprocess.TimeoutExpired("private", 90)
        else:
            out[fault] = [True, 3, 1024, 1024] if fault == "shape" else "0"*64
        return out

    monkeypatch.setattr(ci.base, "_invoke", broken)
    with pytest.raises(InvalidBrief) as exc:
        ci.inspect_control(**args)
    assert "private" not in str(exc.value) and set(exc.value.problems) == {"/control"}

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


def opaque_gray(bits):
    from struct import pack
    from zlib import compress, crc32

    def chunk(name, payload):
        return pack(">I", len(payload)) + name + payload + pack(">I", crc32(name + payload))

    header = pack(">IIBBBBB", 1024, 1024, bits, 0, 0, 0, 0)
    line = bytes(1) + bytes([255]) * (1024 * bits // 8)
    raw = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) +
           chunk(b"IDAT", compress(line * 1024)) + chunk(b"IEND", b""))
    with Image.open(BytesIO(raw)) as im:
        im.load()
        assert im.size == (1024, 1024)
    return raw


@pytest.mark.parametrize("kind", ["canny", "depth"])
@pytest.mark.parametrize("bits", [1, 2, 4, 16])
def test_storage_depth(monkeypatch, args, kind, bits):
    # Pillow 会把 2 位及 4 位灰度解码成 L。按 PNG 本身判断，不能靠解码模式。
    raw = opaque_gray(bits)
    args.update(kind=kind, png=raw, control_sha256=sha256(raw).hexdigest())
    monkeypatch.setattr(ci.base, "_invoke", lambda *_: pytest.fail("unexpected PE"))
    with pytest.raises(InvalidBrief):
        ci.inspect_control(**args)


def depth_pair(points=((9, 17, 255), (10, 17, 255))):
    mask = Image.new("L", (1024, 1024))
    for x, y, value in points:
        mask.putpixel((x, y), value)
    out = BytesIO()
    mask.save(out, "PNG")
    return dict(mask_png=out.getvalue(), mask_pixels_sha256=sha256(mask.tobytes()).hexdigest(),
                content_box=(9, 17, 11, 18), **image(value=64))


@pytest.mark.parametrize("cfg", [True, False])
def test_depth_mask_preserves_valid_black(monkeypatch, args, cfg):
    seen = []

    def invoke(py, packet):
        seen.append(packet)
        return reply(py, packet)

    monkeypatch.setattr(ci.base, "_invoke", invoke)
    args.pop("kind")
    args.update(depth_pair(), classifier_free_guidance=cfg)
    out = ci.inspect_masked_depth(**args)
    assert out["valid_pixels"] == 2 and out["valid_black_pixels"] == 1
    assert out["mask_pixels_sha256"] == args["mask_pixels_sha256"]
    assert out["content_box"] == [9, 17, 11, 18]
    assert not out["inference"] and not out["executable"]
    # 张量相同的两组输入，仍要能区分掩膜。掩膜不添加为第四通道。
    args.update(depth_pair(((9, 17, 255),)))
    other = ci.inspect_masked_depth(**args)
    assert other["valid_pixels"] == 1 and other["valid_black_pixels"] == 0
    assert other["mask_pixels_sha256"] != out["mask_pixels_sha256"]
    assert len(seen) == 2 and seen[0] == seen[1]
    assert other["tensor_sha256"] == out["tensor_sha256"]
    assert out["shape"] == [1 + cfg, 3, 1024, 1024]


def test_depth_mask_before_pe(monkeypatch, args):
    monkeypatch.setattr(ci.base, "_invoke", lambda *_: pytest.fail("unexpected PE"))
    args.pop("kind")
    args.update(depth_pair())
    cases = [
        dict(mask_pixels_sha256="a"*64), dict(mask_png=encode()), dict(mask_png=b"private"),
        *(dict(mask_png=opaque_gray(bits), mask_pixels_sha256=sha256(b"\xff"*1024**2).hexdigest(),
               content_box=(0, 0, 1024, 1024)) for bits in (1, 2, 4, 16)),
        dict(mask_png=encode(mode="RGB")), dict(mask_png=encode(transparency=0)),
        dict(mask_png=encode(side=512)), depth_pair(()), depth_pair(((9, 17, 1),)),
        depth_pair(((10, 17, 255),)), depth_pair(((9, 17, 255), (11, 17, 255))),
        dict(control_sha256="b"*64), image(mode="1"), image(mode="RGB"), image(value=0),
        *(dict(content_box=box) for box in (None, (9,), (9, 17, 10, 18), (-1, 0, 12, 20),
                                          (False, 0, 12, 20), (9, 17, 11, 1025), (9, 17, 11, 17))),
    ]
    for wrong in cases:
        with pytest.raises(InvalidBrief) as err:
            ci.inspect_masked_depth(**(args | wrong))
        assert "private" not in str(err.value)


def test_worker_stop_control_first(args, monkeypatch):
    from packages.A.R16f import worker_guard as guard

    monkeypatch.setattr(guard, "_stopped", False)
    calls = []

    def broken(*a):
        calls.append(True)
        raise subprocess.CalledProcessError(0xC0000005, ["private"])

    monkeypatch.setattr(ci.base, "_invoke", broken)
    with pytest.raises(guard.WorkerStopped):
        ci.inspect_control(**args)
    with pytest.raises(guard.WorkerStopped):
        guard.invoke(broken, None, None)
    assert calls == [True]

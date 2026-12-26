"""仅使用自造色块。没有服务、身份或付费调用。"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import struct
import zlib

from PIL import Image
import pytest

from packages.A.R01b.inputs import verify_input


PROMPT = next(line[2:].encode("utf-8") for line in Path(__file__).with_name("README.md")
              .read_text(encoding="utf-8").splitlines() if line.startswith("> Change only"))


def png(mode="RGB", size=(1024, 1024), level=6):
    data = BytesIO()
    Image.new(mode, size, 45).save(data, format="PNG", compress_level=level)
    return data.getvalue()


def chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


def inspect(raw):
    return verify_input(raw, PROMPT, sha256(raw).hexdigest())


def test_minimal_input_report():
    raw = png()
    assert inspect(raw) == {"stage": "input_only", "image_sha256": sha256(raw).hexdigest(),
                            "prompt_sha256": sha256(PROMPT).hexdigest(),
                            "image_bytes": len(raw), "prompt_bytes": 201}
    assert inspect(png(level=0))["image_bytes"] > len(raw)  # 多个 IDAT


def test_same_pixels_are_not_same_input():
    original = png()
    alternate = png(level=1)
    assert original != alternate
    assert Image.open(BytesIO(original)).tobytes() == Image.open(BytesIO(alternate)).tobytes()
    with pytest.raises(ValueError, match="IMAGE_MISMATCH"):
        verify_input(alternate, PROMPT, sha256(original).hexdigest())


@pytest.mark.parametrize("prompt", [PROMPT + b"\n", PROMPT + b" ", b"\xef\xbb\xbf" + PROMPT,
                                    PROMPT.replace(b"light", b"warm"), None, PROMPT.decode()])
def test_exact_prompt(prompt):
    raw = png()
    with pytest.raises(ValueError, match="PROMPT_MISMATCH"):
        verify_input(raw, prompt, sha256(raw).hexdigest())


@pytest.mark.parametrize("value", [None, "x", "A" * 64, "0" * 63, "0" * 64 + "\n"])
def test_requires_frozen_digest(value):
    with pytest.raises(ValueError, match="FROZEN_DIGEST_REQUIRED"):
        verify_input(png(), PROMPT, value)


@pytest.mark.parametrize("name", [b"tEXt", b"iTXt", b"pHYs", b"eXIf", b"iCCP", b"acTL"])
def test_metadata_rejected_even_if_digest_matches(name):
    image = png()
    extra = chunk(name, b"hidden\0private")
    for offset in (33, len(image) - 12):
        with pytest.raises(ValueError, match="PNG_PROFILE") as error:
            inspect(image[:offset] + extra + image[offset:])
        assert "private" not in str(error.value)


def test_invalid_frames_and_extra_payloads():
    raw = png()
    for item in [b"", png("L"), png("RGBA"), png(size=(1023, 1024)), raw[:-1], raw + b"extra",
                 raw[:-12] + chunk(b"IDAT", zlib.compress(b"other")) + raw[-12:],
                 raw[:33] + chunk(b"IDAT", zlib.compress(b"\0" * (1024 * 3073 + 1))) + raw[-12:],
                 raw[:33] + chunk(b"IDAT", zlib.compress(b"\0" * 34)) + raw[-12:],
                 raw[:33] + chunk(b"IDAT", zlib.compress(b"\5" * (1024 * 3073))) + raw[-12:],
                 raw[:39] + bytes([raw[39] ^ 1]) + raw[40:], raw[:-2] + b"\0\0"]:
        with pytest.raises(ValueError, match="PNG_PROFILE"):
            inspect(item)



def test_r04a_render_and_split_idat():
    from packages.B.R04a.common import render

    raw = render(Image.new("RGB", (20, 10), (95, 111, 138)),
                 dict(crop=dict(x=0, y=0, width=20, height=10),
                      scaled_size=dict(width=1024, height=512), offset=dict(x=0, y=256),
                      target_size=dict(width=1024, height=1024)))
    assert inspect(raw)["stage"] == "input_only"
    compressed = zlib.compress(bytes(1024 * 3073))
    valid = raw[:33] + chunk(b"IDAT", compressed[:3]) + chunk(b"IDAT", compressed[3:]) + raw[-12:]
    assert inspect(valid)["stage"] == "input_only"
    for data in [compressed[:-1], b"corrupt", compressed + b"private"]:
        with pytest.raises(ValueError, match="PNG_PROFILE"):
            inspect(raw[:33] + chunk(b"IDAT", data) + raw[-12:])


def test_mutable_input_refused():
    raw = png()
    with pytest.raises(ValueError, match="IMAGE_MISMATCH"):
        verify_input(bytearray(raw), PROMPT, sha256(raw).hexdigest())

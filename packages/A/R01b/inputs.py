"""R01b 本机输入字节核对。只返回摘要和长度，不判断授权、不保存或发送。"""
from hashlib import sha256
import re
import struct
import zlib


_PROMPT = "fce50b0decfb07f5258e207284a66245ef74163de838e79e3feb75aa2aef6f48"
_HEADER = struct.pack(">II5B", 1024, 1024, 8, 2, 0, 0, 0)
_ROW = 1 + 1024 * 3


def _profile(raw):
    """仅接受 R04a 标准图的单帧、无附加块、RGB8 非交错编码。"""
    if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    view = memoryview(raw)
    stream = zlib.decompressobj()
    pixels = bytearray()
    expected = 1024 * _ROW
    offset = 8
    while offset + 12 <= len(raw):
        size, tag = struct.unpack_from(">I4s", view, offset)
        end = offset + 8 + size
        if end + 4 > len(raw) or zlib.crc32(view[offset + 4:end]) != struct.unpack_from(">I", view, end)[0]:
            return False
        data = view[offset + 8:end]
        if offset == 8:
            if tag != b"IHDR" or data != _HEADER:
                return False
        elif tag == b"IDAT":
            # 为解压后的扫描行设置上限，并拒绝附带的第二个压缩流。
            pixels.extend(stream.decompress(data, expected + 1 - len(pixels)))
            if len(pixels) > expected or stream.unused_data or stream.unconsumed_tail:
                return False
        elif tag == b"IEND":
            return (size == 0 and end + 4 == len(raw) and stream.eof
                    and len(pixels) == expected and all(code <= 4 for code in pixels[::_ROW]))
        else:
            return False
        offset = end + 4
    return False


def verify_input(image: bytes, prompt: bytes, frozen_sha256: str) -> dict:
    """核对一次请求的候选字节。摘要来自独立冻结记录，不可在调用处从候选图现算。"""
    if not isinstance(frozen_sha256, str) or not re.fullmatch("[0-9a-f]{64}", frozen_sha256):
        raise ValueError("FROZEN_DIGEST_REQUIRED")
    if type(prompt) is not bytes or sha256(prompt).hexdigest() != _PROMPT:
        raise ValueError("PROMPT_MISMATCH")
    if type(image) is not bytes or sha256(image).hexdigest() != frozen_sha256:
        raise ValueError("IMAGE_MISMATCH")
    try:
        valid = _profile(image)
    except zlib.error:
        valid = False
    if not valid:
        raise ValueError("PNG_PROFILE")
    return dict(stage="input_only", image_sha256=frozen_sha256, prompt_sha256=_PROMPT,
                image_bytes=len(image), prompt_bytes=len(prompt))

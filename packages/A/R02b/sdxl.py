"""本机 SDXL 1.0 双分词检查。仅接受本机操作者指定的受信环境。"""
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock


MODEL = "stabilityai/stable-diffusion-xl-base-1.0"
REVISION = "462165984030d82259a11f4367a4eed129e94a7b"
# 已按 GPU/models.json 的 Git 文件对象复核。只把这八个文件交给分词器。
_COMMON = {
    "merges.txt": "9fd691f7c8039210e0fced15865466c65820d09b63988b0174bfe25de299051a",
    "vocab.json": "e089ad92ba36837a0d31433e555c8f45fe601ab5c221d4f607ded32d9f7a4349",
}
_FILES = {
    "tokenizer": {
        **_COMMON,
        "special_tokens_map.json": "c4864a9376a8401918425bed71fc14fc0e81f9b59ec45c1cf96cccb2df508eac",
        "tokenizer_config.json": "19d7b034cb0cc3ce9766c2231373ab8aa8991fc72e2c8f76558bfaae3de0d563",
    },
    "tokenizer_2": {
        **_COMMON,
        "special_tokens_map.json": "f118ab3a983206e4f32583448de6bd6aae4ee21869135cef1f5848a753cdaab6",
        "tokenizer_config.json": "c9d23941f76a41cbd50eda9290f57be7828f0a7a677939e9ef181f7e12bd1bdf",
    },
}


def _stage(model, dest):
    if not model.is_absolute() or model.anchor.startswith(("//", "\\\\")) or model.resolve(strict=True) != model:
        raise ValueError("model directory")
    for sub, files in _FILES.items():
        (dest / sub).mkdir()
        for name, digest in files.items():
            path = model / sub / name
            if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 2**21:
                raise ValueError("file")
            data = path.read_bytes()
            if sha256(data).hexdigest() != digest:
                raise ValueError("digest")
            (dest / sub / name).write_bytes(data)


def _worker(root, texts):
    # 在单独的 PE 解释器运行，避免把模型依赖装入 CI 或 Web 进程。
    from importlib.util import find_spec
    from importlib.metadata import version

    if (version("transformers") != "4.55.4" or version("tokenizers") != "0.21.4"
            or find_spec("ftfy") is not None):
        raise ValueError("tokenizer environment")
    from transformers import CLIPTokenizer

    result = {}
    for sub in _FILES:
        tokenizer = CLIPTokenizer.from_pretrained(str(root / sub), local_files_only=True)
        if tokenizer.model_max_length != 77 or tokenizer.is_fast:
            raise ValueError("tokenizer")
        result[sub] = tokenizer(texts, add_special_tokens=True, padding=False,
                                truncation=False, verbose=False).input_ids
    json.dump(result, sys.stdout)


def _measure(python, model, texts):
    if not python.is_absolute() or python.anchor.startswith(("//", "\\\\")) or not python.is_file():
        raise ValueError("interpreter")
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "PATH", "TEMP", "TMP") if k in os.environ}
    env.update(USE_TORCH="0", USE_TF="0", USE_FLAX="0", CUDA_VISIBLE_DEVICES="-1",
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               TOKENIZERS_PARALLELISM="false")
    with TemporaryDirectory() as tmp:
        env["HF_HOME"] = tmp
        proc = subprocess.run([str(python), "-I", "-B", "-X", "utf8", str(Path(__file__).resolve())],
                              input=json.dumps([str(model), texts]).encode("ascii"), capture_output=True, check=True,
                              timeout=45, cwd=tmp, env=env)
    return json.loads(proc.stdout)


_tokenizer_slot = Lock()
_tokenizer_stopped = False


def _guarded_measure(python, model, texts, before_measure):
    """长度预览和正式检查共用单一进程槽，不排队保留待测文字。"""
    from .compiler import TokenizerBusy, TokenizerStopped

    global _tokenizer_stopped
    if not _tokenizer_slot.acquire(blocking=False):
        raise TokenizerBusy()
    try:
        if not _tokenizer_stopped:
            # 获取分词槽后再执行调用方的授权检查。回调不进入子进程或请求正文。
            if before_measure is not None:
                before_measure()
            try:
                return _measure(python, model, texts)
            except subprocess.CalledProcessError as exc:
                # Windows STATUS_ACCESS_VIOLATION 的两种整数表示。
                if exc.returncode not in (0xC0000005, -1073741819):
                    raise
                _tokenizer_stopped = True
    finally:
        _tokenizer_slot.release()
    # 在异常处理范围外构造公开错误，避免保留子进程的原始输出。
    raise TokenizerStopped()


def _counter(texts, rows):
    if not isinstance(rows, list) or len(rows) != len(texts):
        raise ValueError("rows")
    for ids in rows:
        if (not isinstance(ids, list) or len(ids) < 2 or ids[0] != 49406 or ids[-1] != 49407
                or any(type(i) is not int or not 0 <= i <= 49407 for i in ids)):
            raise ValueError("ids")
    lookup = dict(zip(texts, rows, strict=True))

    def count(text, *, add_special_tokens, padding, truncation):
        if not add_special_tokens or padding or truncation:
            raise ValueError("options")
        return lookup[text]

    return count


def _counters(prompt, prefixes, pe_python, model_dir, before_measure):
    from .compiler import InvalidBrief

    texts = [prompt["positive"]]
    if prompt["negative"] is not None:
        texts.append(prompt["negative"])
    texts.extend(prefix for _, prefix in prefixes)
    texts = list(dict.fromkeys(texts))
    try:
        result = _guarded_measure(Path(pe_python), Path(model_dir), texts, before_measure)
        if not isinstance(result, dict) or set(result) != set(_FILES):
            raise ValueError("incomplete")
        counters = {(MODEL + "/" + sub, REVISION): _counter(texts, result[sub]) for sub in _FILES}
        # 第二套会把半角感叹号识别为特殊词元。两套独立计数，不比较编号或长度。
    except InvalidBrief:
        raise
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        # from None 只隐藏回溯显示，异常链仍可能保留子进程参数和输出。
        pass
    else:
        return counters
    raise InvalidBrief({"/tokenizers": "本机分词环境、文件或返回结果未通过核对"})


def preview_lengths(snapshot, capability, *, pe_python, model_dir, before_measure=None, **inputs):
    """评估同一文本用于固定 SDXL 分词器时的长度。不得作为原能力的排队记录。"""
    from .compiler import InvalidBrief, replay, _prefixes

    snapshot = deepcopy(snapshot)
    prompt = replay(snapshot, deepcopy(capability), **inputs)
    prefixes = list(_prefixes(snapshot["segments"], prompt["language"]))
    if not prefixes or prefixes[-1][1] != prompt["positive"]:
        raise InvalidBrief({"/segments": "分段与提示不符"})
    counters = _counters(prompt, prefixes, pe_python, model_dir, before_measure)

    def lengths(text):
        return [len(counters[(MODEL + "/" + sub, REVISION)](
            text, add_special_tokens=True, padding=False, truncation=False)) for sub in _FILES]

    return dict(stage="length_preview", revision=REVISION, limit=77, tokenizers=list(_FILES),
                prefixes=[dict(field=field, counts=lengths(text)) for field, text in prefixes],
                negative=None if prompt["negative"] is None else lengths(prompt["negative"]))


def checked_prompt(snapshot, capability, *, pe_python, model_dir, before_measure=None, **inputs):
    """原样重放后计数。路径是受信启动参数，禁止从请求、模板或数据库读取。"""
    from .compiler import InvalidBrief, check_lengths, replay, _prefixes, _tokenizer_specs

    snapshot, capability = deepcopy(snapshot), deepcopy(capability)
    prompt = replay(snapshot, capability, **inputs)
    model = capability["model"]
    if model["model_id"] != MODEL or model["revision"] != REVISION:
        raise InvalidBrief({"/capability/model": "请核对固定的 SDXL 模型修订"})
    _tokenizer_specs(capability)
    segments = snapshot["segments"]
    counters = _counters(prompt, _prefixes(segments, prompt["language"]), pe_python, model_dir, before_measure)
    checks = check_lengths(prompt, capability, counters, segments=segments)
    return dict(prompt, token_checks=checks)


if __name__ == "__main__":
    if not sys.flags.isolated or os.environ.get("HF_HUB_OFFLINE") != "1":
        sys.exit(2)
    directory, batch = json.load(sys.stdin)
    with TemporaryDirectory(dir=Path.cwd()) as temp:
        _stage(Path(directory), Path(temp))
        _worker(Path(temp), batch)

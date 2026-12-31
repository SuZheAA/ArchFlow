"""按版本号回读已核验的本机配对实验。只处理只读、已冻结的私有恢复副本。"""
import argparse
from datetime import datetime, timezone
from io import BytesIO
import json
import math
from pathlib import Path
import re

from PIL import Image

from packages.A.GPU import analysis as qa, weights
from . import paired_scheduler


def _digest(value):
    return qa.sha(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def _plain(path):
    for node in (path, *path.parents):
        if node.is_symlink() or getattr(node, "is_junction", lambda: False)():
            raise ValueError("link")
    qa.require(path.is_file(), "missing file")
    return path.read_bytes()


def _current(meta):
    end = datetime.fromisoformat(meta["use_until"])
    qa.require(end.tzinfo is not None and datetime.now(timezone.utc) < end, "expired")


def _unique(pairs):
    data = dict(pairs)
    qa.require(len(data) == len(pairs), "duplicate field")
    return data


def _load(raw):
    return json.loads(raw, object_pairs_hook=_unique)


def _finite(value):
    # 排除 bool。过大的整数不能转换为浏览器使用的有限数。
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _measurements(row):
    # 在生成索引前核对每次回执，不能等选中某一帧时再转换成秒和 MiB。
    qa.require(all(type(row[key]) is int for key in ("steps", "peak_allocated", "peak_reserved"))
               and _finite(row["total_s"]) and _finite(row["peak_reserved"]), "measurement types")
    samples = row["telemetry"]
    qa.require(isinstance(samples, list) and samples
               and all(isinstance(sample, dict) and _finite(sample.get("gpu_pct"))
                       and 0 <= sample["gpu_pct"] <= 100 for sample in samples), "telemetry samples")
    control = row["control"]
    qa.require(control is None or (isinstance(control, dict) and all(_finite(x) for x in control.values())),
               "control values")


def reopen(root, inventory, pin, batch, version=None):
    """不传版本返回六个索引项。指定完整版本时重新核对整组，再返回单条材料。"""
    return _read_batch(root, inventory, pin, batch, version, None)


def _read_batch(root, inventory, pin, batch, version, prepare):
    """只读冻结副本。预览编码也在本次核对范围内。"""
    qa.require(root.is_absolute() and inventory.is_absolute() and root.is_dir()
               and ".." not in root.parts and ".." not in inventory.parts, "path")
    qa.require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", batch), "batch")
    if version is not None:
        qa.require(re.fullmatch("[0-9a-f]{64}", version), "version")
    data = _plain(inventory)
    qa.require(qa.sha(data) == pin, "inventory digest")
    files = _load(data)
    checked = set()

    def verify(name):
        raw = _plain(root / name)
        entry = files.get(name)
        qa.require(isinstance(entry, list) and len(entry) == 2 and type(entry[0]) is int
                   and entry == [len(raw), qa.sha(raw)], "file digest")
        return raw

    def read(name):
        raw = verify(name)
        checked.add(name)
        return raw

    def output(name):
        return read("outputs/" + batch + "/" + name)

    def obj(name):
        return _load(output(name + ".json"))

    failure = "outputs/" + batch + "/failure.json"

    def check_batch():
        qa.require(failure not in files and not (root / failure).exists()
                   and not (root / failure).is_symlink(), "failed batch")

    check_batch()
    original = read("inputs/input.json")
    meta = _load(original)
    _current(meta)
    qa.require(type(meta["resolution"]) is int and type(meta["valid_pixels"]) is int
               and all(type(x) is int for x in meta["canny"])
               and _finite(meta["near"]) and _finite(meta["far"]), "source numbers")
    qa.require(_digest(meta) == _digest(obj("input")), "source identity")
    originals = {k: read("inputs/" + k + ".png") for k in qa.NAMES}
    _, images = qa.inputs(root / "inputs", qa.sha(original))
    for key, raw in originals.items():
        qa.require(qa.sha(raw) == meta["files"][key], "source image")
        with Image.open(BytesIO(raw), formats=["PNG"]) as im:
            qa.require(im.size == (512, 512) and im.tobytes() == images[key].tobytes(), "source pixels")
    settings = obj("settings")
    qa.require(_digest(settings) == _digest(qa.config(qa.HERE / "technical.json")), "settings")
    models = obj("models")
    pinned = weights.files()
    qa.require(isinstance(models, list) and len(models) == len(pinned), "model count")
    for actual, expected in zip(models, pinned):
        checksum = actual["sha256"]
        qa.require(re.fullmatch("[0-9a-f]{64}", checksum)
                   and type(actual["bytes"]) is int
                   and actual == dict(expected, sha256=expected["sha256"] or checksum), "model revision")
    scripts = obj("scripts")
    run = obj("run")
    qa.require(isinstance(scripts, dict) and scripts and run["phase"] == "paired" and run["inputs"] == qa.sha(original)
               and run["weights"] == _digest(models) and run["script"] == _digest(scripts)
               and run["config"] == qa.CONFIG_SHA and run["environment"], "run identity")
    log = output("attempts.jsonl")
    qa.require(log.endswith(b"\n"), "partial log")
    rows = [_load(line) for line in log.splitlines()]
    for row in rows:
        _measurements(row)
    qa.validate(rows)
    paired_scheduler.verify(models, settings, rows, _digest)
    complete = dict(planned=6, not_started=0, damaged_tail=False, confirmed_started=6,
                    attempts=6, ok=6, oom=0, human_review=None)
    metrics = obj("metrics")
    summary = metrics["summary"]
    qa.require(_digest(obj("counts")) == _digest(complete)
               and complete.keys() <= summary.keys()
               and _digest({k: summary[k] for k in complete}) == _digest(complete), "batch counts")
    records = metrics["records"]
    qa.require(isinstance(records, list) and len(records) == len(rows), "export count")
    for row, record in zip(rows, records):
        qa.require("condition_adherence" in record and
                   _digest({k: v for k, v in record.items() if k != "condition_adherence"}) == _digest(row),
                   "export identity")
    index = []
    selected = None
    for row in rows:
        qa.require(all(key in row for key in run) and _digest({key: row[key] for key in run}) == _digest(run),
                   "mixed runs")
        arm, repeat = row["arm"], row["run"]
        qa.require(row["arm_name"] == qa.LABELS[arm], "arm name")
        raw = output(arm + "-" + repeat + ".png")
        qa.require(qa.sha(raw) == row["output"], "output identity")
        with Image.open(BytesIO(raw), formats=["PNG"]) as im:
            qa.require(im.size == (512, 512) and im.mode == "RGB" and not im.is_animated, "image")
            im.load()
            qa.require(any(lo != hi for lo, hi in im.getextrema()), "constant output")
        # 同一臂冷热可能逐字节相同。版本必须同时绑定原清单、批次和调用位置。
        key = _digest(["paired-v1", pin, batch, arm, repeat, row["output"]])
        info = dict(version=key, arm=arm, repeat=repeat, output_sha256=row["output"])
        index.append(info)
        if key == version:
            selected = dict(info, images=images, output=raw, settings=settings, models=models,
                            prompt_version=run["config"], request=row, source=meta)
    _current(meta)
    if version is not None:
        qa.require(selected is not None, "unknown version")
    result = index if version is None else selected
    if prepare is not None:
        result = prepare(result)

    # 逐件核对或编码时，已读的其他分支也可能失效。只复读本次使用的文件。
    _current(meta)
    check_batch()
    for name in sorted(checked):
        verify(name)
    qa.require(qa.sha(_plain(inventory)) == pin, "inventory digest")
    check_batch()
    _current(meta)
    return result


def main():
    cli = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("inventory", type=Path)
    cli.add_argument("pin")
    cli.add_argument("batch")
    cli.add_argument("version", nargs="?")
    args = cli.parse_args()
    try:
        result = reopen(**vars(args))
        if args.version:
            result = {key: result[key] for key in ("version", "arm", "repeat", "output_sha256",
                                                   "prompt_version")}
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, Image.DecompressionBombError):
        cli.error("请检查恢复副本、完整版本号、独立清单摘要和有效授权")


if __name__ == "__main__":
    main()

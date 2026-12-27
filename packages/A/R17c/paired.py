"""按版本号回读已核验的本机配对实验。只处理只读、已冻结的私有恢复副本。"""
import argparse
from datetime import datetime, timezone
from io import BytesIO
import json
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


def reopen(root, inventory, pin, batch, version=None):
    """不传版本返回六个索引项。指定完整版本时重新核对整组，再返回单条材料。"""
    qa.require(root.is_absolute() and inventory.is_absolute() and root.is_dir()
               and ".." not in root.parts and ".." not in inventory.parts, "path")
    qa.require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", batch), "batch")
    if version is not None:
        qa.require(re.fullmatch("[0-9a-f]{64}", version), "version")
    data = _plain(inventory)
    qa.require(qa.sha(data) == pin, "inventory digest")
    files = json.loads(data)

    def read(name):
        raw = _plain(root / name)
        qa.require(files.get(name) == [len(raw), qa.sha(raw)], "file digest")
        return raw

    def output(name):
        return read("outputs/" + batch + "/" + name)

    def obj(name):
        return json.loads(output(name + ".json"))

    failure = "outputs/" + batch + "/failure.json"
    qa.require(failure not in files and not (root / failure).exists()
               and not (root / failure).is_symlink(), "failed batch")
    original = read("inputs/input.json")
    meta = json.loads(original)
    _current(meta)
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
                   and actual == dict(expected, sha256=expected["sha256"] or checksum), "model revision")
    scripts = obj("scripts")
    run = obj("run")
    qa.require(isinstance(scripts, dict) and scripts and run["phase"] == "paired" and run["inputs"] == qa.sha(original)
               and run["weights"] == _digest(models) and run["script"] == _digest(scripts)
               and run["config"] == qa.CONFIG_SHA and run["environment"], "run identity")
    log = output("attempts.jsonl")
    qa.require(log.endswith(b"\n"), "partial log")
    rows = [json.loads(line) for line in log.splitlines()]
    qa.validate(rows)
    paired_scheduler.verify(models, settings, rows, _digest)
    complete = dict(planned=6, not_started=0, damaged_tail=False, confirmed_started=6,
                    attempts=6, ok=6, oom=0, human_review=None)
    metrics = obj("metrics")
    summary = metrics["summary"]
    qa.require(_digest(obj("counts")) == _digest(complete)
               and _digest({k: summary.get(k) for k in complete}) == _digest(complete), "batch counts")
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
    if version is None:
        return index
    qa.require(selected is not None, "unknown version")
    return selected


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
    except (OSError, ValueError, KeyError, TypeError, AttributeError, Image.DecompressionBombError):
        cli.error("请检查恢复副本、完整版本号、独立清单摘要和有效授权")


if __name__ == "__main__":
    main()

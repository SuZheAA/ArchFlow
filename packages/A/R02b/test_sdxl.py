"""仅使用自造词元和本地文件。实际分词器按 README 单独复验。"""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
import sys

import pytest

from packages.A.R02b import sdxl
from packages.A.R02b.compiler import compile_brief, InvalidBrief
from packages.A.R02b.test_compiler import LIVE, RECORDS


PATHS = dict(pe_python="unused-python", model_dir="unused-dir")


def snapshot(cap=LIVE, **changes):
    brief = dict(deepcopy(RECORDS[18]), source_view_id=None,
                 camera=dict(mode="explicit", azimuth=0, elevation=0, focal35=35))
    return compile_brief({**brief, **changes}, cap)


def tables(texts, length):
    return {name: [[49406] + [1] * (length(t) - 2) + [49407] for t in texts]
            for name in ("tokenizer", "tokenizer_2")}


def test_checks_are_separate_from_snapshot(monkeypatch):
    def measure(python, model, texts):
        assert len(texts) == len(set(texts))
        return tables(texts, lambda t: 5 if t == "水印" else 77)

    monkeypatch.setattr(sdxl, "_measure", measure)
    original = snapshot(avoid="水印")
    before = deepcopy(original)
    result = sdxl.checked_prompt(original, LIVE, **PATHS)
    assert result["token_checks"] == [dict(t, positive=77, negative=5) for t in LIVE["tokenizers"]]
    assert original == before
    empty = sdxl.checked_prompt(snapshot(), LIVE, **PATHS)
    assert all(c["negative"] is None for c in empty["token_checks"])


@pytest.mark.parametrize("side", ["positive", "negative"])
def test_rejects_overflow(monkeypatch, side):
    def measure(python, model, texts):
        def size(t):
            overflow = "焦距" in t if side == "positive" else t == "水印"
            return 78 if overflow else 77
        return tables(texts, size)

    monkeypatch.setattr(sdxl, "_measure", measure)
    with pytest.raises(InvalidBrief, match=side + ".*78.*" + ("camera,materials" if side == "positive" else "avoid")):
        sdxl.checked_prompt(snapshot(avoid="水印"), LIVE, **PATHS)


def test_reject_before_start(monkeypatch):
    monkeypatch.setattr(sdxl, "_measure", lambda *_: pytest.fail("must not start worker"))
    edited = snapshot()
    edited["prompt"]["positive"] = "changed"
    with pytest.raises(InvalidBrief, match="snapshot"):
        sdxl.checked_prompt(edited, LIVE, **PATHS)
    bad = dict(LIVE, tokenizers=LIVE["tokenizers"][:1])
    with pytest.raises(InvalidBrief, match="两套"):
        sdxl.checked_prompt(snapshot(bad), bad, **PATHS)
    changed = deepcopy(LIVE)
    changed["model"]["revision"] = "a" * 40
    for spec in changed["tokenizers"]:
        spec["revision"] = changed["model"]["revision"]
    with pytest.raises(InvalidBrief, match="修订"):
        sdxl.checked_prompt(snapshot(changed), changed, **PATHS)


@pytest.mark.parametrize("fault", ["timeout", "output", "missing", "out_of_range", "eos", "malformed", "short"])
def test_worker_failure(monkeypatch, fault):
    def measure(python, model, texts):
        if fault == "timeout":
            raise TimeoutExpired("private-command", 45)
        if fault == "output":
            raise ValueError("private-output")
        rows = tables(texts, lambda t: 4)
        if fault == "missing":
            del rows["tokenizer_2"]
        elif fault == "out_of_range":
            rows["tokenizer_2"][0][1] = 49408
        else:
            for r in rows.values():
                if fault == "short":
                    r.pop()
                elif fault == "eos":
                    r[0][-1] = 0
                else:
                    r[0][1] = True
        return rows

    monkeypatch.setattr(sdxl, "_measure", measure)
    with pytest.raises(InvalidBrief, match="本机分词") as err:
        sdxl.checked_prompt(snapshot(), LIVE, **PATHS)
    assert "private" not in str(err.value)


def test_only_pinned_bytes(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    data = b"test fixture"
    monkeypatch.setattr(sdxl, "_FILES", {"tokenizer": {"vocab.json": sha256(data).hexdigest()}})
    model = root / "model"
    (model / "tokenizer").mkdir(parents=True)
    target = model / "tokenizer/vocab.json"
    target.write_bytes(data)
    (target.parent / "extra.json").write_bytes(b"not loaded")
    for index in range(2):
        dest = root / str(index)
        dest.mkdir()
        if index == 0:
            sdxl._stage(model, dest)
            assert (dest / "tokenizer/vocab.json").read_bytes() == data
            assert not (dest / "tokenizer/extra.json").exists()
        else:
            target.write_bytes(data[::-1])
            with pytest.raises(ValueError, match="digest"):
                sdxl._stage(model, dest)


def test_worker_boundary(monkeypatch, tmp_path):
    monkeypatch.setenv("ARCHFLOW_PRIVATE", "unrelated")
    snap = snapshot()

    def run(cmd, **opts):
        assert "-I" in cmd and "-B" in cmd and opts["timeout"] == 45
        assert opts["check"] and opts["capture_output"]
        assert "ARCHFLOW_PRIVATE" not in opts["env"]
        assert opts["env"]["HF_HUB_OFFLINE"] == opts["env"]["TRANSFORMERS_OFFLINE"] == "1"
        assert opts["env"]["USE_TORCH"] == "0"
        model, texts = json.loads(opts["input"])
        assert model == str(tmp_path) and snap["prompt"]["positive"] in texts
        assert snap["prompt"]["positive"] not in str(cmd)
        return CompletedProcess(cmd, 0, stdout=json.dumps(tables(texts, lambda t: 4)).encode())

    monkeypatch.setattr(sdxl.subprocess, "run", run)
    result = sdxl.checked_prompt(snap, LIVE, pe_python=Path(sys.executable), model_dir=tmp_path)
    assert [row["positive"] for row in result["token_checks"]] == [4, 4]

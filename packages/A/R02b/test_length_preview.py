"""固定的合成分词结果只能验证预览协议，不是模型成绩。"""
from copy import deepcopy

import pytest

from packages.A.R02b import sdxl
from packages.A.R02b.compiler import InvalidBrief, compile_brief, digest
from packages.A.R02b.test_compiler import CAP, LIVE
from packages.A.R02b.test_sdxl import PATHS, snapshot, tables


def test_preview_counts_each_full_prefix_without_disclosing_text(monkeypatch):
    calls = []

    def measure(python, model, texts):
        calls.append(texts)
        values = tables(texts, lambda t: 77 if "漫射" in t else 5)
        for t, ids in zip(texts, values["tokenizer_2"], strict=True):
            if "漫射" in t:
                ids[-1:-1] = [0, 0]
        return values

    monkeypatch.setattr(sdxl, "_measure", measure)
    snap = snapshot(CAP)
    original = deepcopy(snap)
    data = sdxl.preview_lengths(snap, CAP, **PATHS)
    assert snap == original and not snap["prompt"]["token_checks"]
    assert len(calls) == 1
    positive = snap["prompt"]["positive"]
    assert set(calls[0]) == {positive[:i+1] for i, ch in enumerate(positive) if ch == "。"}
    assert len(calls[0]) == len(set(calls[0]))
    assert data == dict(stage="length_preview", revision=sdxl.REVISION, limit=77,
                        tokenizers=["tokenizer", "tokenizer_2"], negative=None,
                        prefixes=[dict(field=r["key"], counts=[5, 5] if i < 5 else [77, 79])
                                  for i, r in enumerate(snap["segments"])])
    with pytest.raises(InvalidBrief, match="固定"):
        sdxl.checked_prompt(snap, CAP, **PATHS)


def test_translation_and_separate_negative(monkeypatch):
    snap = snapshot(avoid="水印")

    translation = dict(version="en-1", approved=True, zh_digest=digest(snap["segments"]),
                       segments={s["key"]: "omit" if s["key"] == "avoid" else "house" for s in snap["segments"]})
    translated = compile_brief(snap["brief"], LIVE, translation=translation)

    def measure(python, model, texts):
        assert "house house" in texts and "omit" in texts
        return tables(texts, lambda t: 78 if t == "omit" else len(t.split())+2)

    monkeypatch.setattr(sdxl, "_measure", measure)
    with pytest.raises(InvalidBrief, match="translation|snapshot"):
        sdxl.preview_lengths(translated, LIVE, **PATHS)
    report = sdxl.preview_lengths(translated, LIVE, translation=translation, **PATHS)
    assert report["negative"] == [78, 78]
    assert len(report["prefixes"]) == len(snap["segments"]) - 1
    for i, item in enumerate(report["prefixes"]):
        assert item["field"] != "avoid" and item["counts"] == [i+3, i+3]


def test_no_measurement_after_edit_or_missing_second_result(monkeypatch):
    snap = snapshot(CAP)
    altered = deepcopy(snap)
    altered["segments"][0]["zh"] += "。"
    monkeypatch.setattr(sdxl, "_measure", lambda *_: pytest.fail("must replay first"))
    with pytest.raises(InvalidBrief):
        sdxl.preview_lengths(altered, CAP, **PATHS)
    monkeypatch.setattr(sdxl, "_measure", lambda *_: {"tokenizer": []})
    with pytest.raises(InvalidBrief, match="本机分词"):
        sdxl.preview_lengths(snap, CAP, **PATHS)

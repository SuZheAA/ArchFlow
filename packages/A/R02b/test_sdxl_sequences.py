"""验证独立分词结果和真实 Python 子进程约束，不依赖词表或外网。"""
import sys
from pathlib import Path

import pytest

from packages.A.R02b import sdxl
from packages.A.R02b.compiler import InvalidBrief
from packages.A.R02b.test_sdxl import LIVE, PATHS, snapshot, tables


def test_distinct_sequences_are_not_a_worker_error(monkeypatch):
    def measure(python, model, texts):
        rows = tables(texts, lambda t: 4)
        for t, ids in zip(texts, rows["tokenizer_2"], strict=True):
            # 第二套分词器可能使用编号 0 表示正文感叹号，不可当作填充删除。
            ids[1:-1] = [1, 0, 0, 0] if t == "wow!!!" else [1, 0]
        return rows

    monkeypatch.setattr(sdxl, "_measure", measure)
    result = sdxl.checked_prompt(snapshot(avoid="wow!!!"), LIVE, **PATHS)
    assert result["token_checks"] == [dict(LIVE["tokenizers"][0], positive=4, negative=4),
                                      dict(LIVE["tokenizers"][1], positive=4, negative=6)]


@pytest.mark.parametrize("side", ["positive", "negative"])
def test_second_alone_overflows(monkeypatch, side):
    def measure(python, model, texts):
        rows = tables(texts, lambda t: 77)
        for t, ids in zip(texts, rows["tokenizer_2"], strict=True):
            if ("焦距" in t if side == "positive" else t == "wow!!!"):
                ids[-1:-1] = [0, 0]
        return rows

    monkeypatch.setattr(sdxl, "_measure", measure)
    field = "camera,materials" if side == "positive" else "avoid"
    with pytest.raises(InvalidBrief, match=side + ".*tokenizer_2.*79.*" + field):
        sdxl.checked_prompt(snapshot(avoid="wow!!!"), LIVE, **PATHS)


def test_isolated_python_process(monkeypatch, tmp_path):
    # 只替代子脚本，无需安装或导入 PE。真实走标准输入与进程边界。
    worker = tmp_path / "fixture.py"
    marker = tmp_path / "cwd.txt"
    worker.write_text("""
import json, os, sys
from pathlib import Path
assert sys.flags.isolated and sys.dont_write_bytecode and len(sys.argv) == 1
assert not any(k in os.environ for k in ('ARCHFLOW_PRIVATE', 'HTTPS_PROXY', 'PYTHONPATH'))
assert os.environ['HF_HUB_OFFLINE'] == os.environ['TRANSFORMERS_OFFLINE'] == '1'
assert os.environ['USE_TORCH'] == '0' and os.environ['CUDA_VISIBLE_DEVICES'] == '-1'
folder, texts = json.load(sys.stdin)
assert folder == str(Path(__file__).parent) and 'wow!!!' in texts
Path(__file__).with_name('cwd.txt').write_text(str(Path.cwd()), encoding='utf8')
json.dump({s: [[49406, 1, 49407] for _ in texts] for s in ['tokenizer', 'tokenizer_2']}, sys.stdout)
""", encoding="utf8")
    for name in ("ARCHFLOW_PRIVATE", "HTTPS_PROXY", "PYTHONPATH"):
        monkeypatch.setenv(name, "synthetic")
    monkeypatch.setattr(sdxl, "__file__", str(worker))
    result = sdxl.checked_prompt(snapshot(avoid="wow!!!"), LIVE, pe_python=sys.executable, model_dir=tmp_path)
    assert [c["negative"] for c in result["token_checks"]] == [3, 3]
    assert not Path(marker.read_text("utf8")).exists()

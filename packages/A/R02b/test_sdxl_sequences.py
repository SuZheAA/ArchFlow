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


@pytest.mark.parametrize("code", [3221225477, -1073741819])
@pytest.mark.parametrize("first", ["preview_lengths", "checked_prompt"])
def test_stop_after_native_crash(monkeypatch, tmp_path, code, first):
    from subprocess import CalledProcessError
    monkeypatch.setattr(sdxl, "_tokenizer_stopped", False, raising=False)
    attempts = []
    snap = snapshot()

    def crash(*args, **kw):
        attempts.append(1)
        raise CalledProcessError(code, ["private"], output=b"private", stderr=b"private")

    monkeypatch.setattr(sdxl.subprocess, "run", crash)
    for operation in (getattr(sdxl, first), sdxl.checked_prompt, sdxl.preview_lengths):
        with pytest.raises(InvalidBrief) as err:
            operation(snap, LIVE, pe_python=sys.executable, model_dir=tmp_path)
        assert set(err.value.problems) == {"/tokenizers"}
        assert "private" not in str(err.value)
    assert attempts == [1]
    assert err.value.__context__ is None


def test_ordinary_exit_does_not_latch(monkeypatch, tmp_path):
    from subprocess import CalledProcessError, CompletedProcess
    import json
    calls = []

    def measure(cmd, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise CalledProcessError(1, cmd)
        _, texts = json.loads(kw["input"])
        return CompletedProcess(cmd, 0, stdout=json.dumps(tables(texts, lambda t: 4)).encode())

    monkeypatch.setattr(sdxl.subprocess, "run", measure)
    with pytest.raises(InvalidBrief):
        sdxl.preview_lengths(snapshot(), LIVE, pe_python=sys.executable, model_dir=tmp_path)
    assert sdxl.checked_prompt(snapshot(), LIVE, pe_python=sys.executable, model_dir=tmp_path)["token_checks"]
    assert calls == [1, 1]


def test_concurrent_preview_never_starts_second_worker(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from subprocess import CalledProcessError

    monkeypatch.setattr(sdxl, "_tokenizer_stopped", False, raising=False)
    started, release = Event(), Event()
    calls = []

    def measure(cmd, **kw):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        raise CalledProcessError(0xC0000005, cmd)

    monkeypatch.setattr(sdxl.subprocess, "run", measure)
    paths = dict(pe_python=sys.executable, model_dir=tmp_path)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(sdxl.checked_prompt, snapshot(), LIVE, **paths)
        try:
            assert started.wait(5)
            with pytest.raises(InvalidBrief):
                sdxl.preview_lengths(snapshot(), LIVE, **paths)
        finally:
            release.set()
        with pytest.raises(InvalidBrief) as failure:
            pending.result(timeout=5)
        assert calls == [1]
        assert failure.value.__context__ is None


@pytest.mark.parametrize("name", ["preview_lengths", "checked_prompt"])
def test_authorization_inside_slot_and_recovery(monkeypatch, name):
    from packages.A.R02b.compiler import TokenizerBusy, TokenizerStopped

    operation = getattr(sdxl, name)
    snap = snapshot()
    events = []

    def deny():
        events.append("denied")
        raise InvalidBrief({"/rights": "授权已到期"})

    def approve():
        events.append("approved")
        with pytest.raises(TokenizerBusy):
            sdxl.preview_lengths(snap, LIVE, before_measure=deny, **PATHS)

    def measure(python, model, texts):
        events.append("measured")
        return tables(texts, lambda text: 4)

    monkeypatch.setattr(sdxl, "_measure", measure)
    with pytest.raises(InvalidBrief) as refused:
        operation(snap, LIVE, before_measure=deny, **PATHS)
    assert set(refused.value.problems) == {"/rights"}
    assert events == ["denied"]
    operation(snap, LIVE, before_measure=approve, **PATHS)
    assert events == ["denied", "approved", "measured"]
    monkeypatch.setattr(sdxl, "_tokenizer_stopped", True)
    with pytest.raises(TokenizerStopped):
        operation(snap, LIVE, before_measure=deny, **PATHS)
    assert events == ["denied", "approved", "measured"]


@pytest.mark.parametrize("name", ["preview_lengths", "checked_prompt"])
@pytest.mark.parametrize("timeout", [False, True])
def test_ordinary_failure_drops_process_context(monkeypatch, capsys, name, timeout):
    import subprocess
    import traceback

    operation = getattr(sdxl, name)
    snap = snapshot()
    marker = "synthetic-process-marker"
    attempts = []

    def measure(python, model, texts):
        attempts.append(1)
        if len(attempts) == 1:
            raw = dict(output=marker.encode(), stderr=marker.encode())
            if timeout:
                raise subprocess.TimeoutExpired([marker], 1, **raw)
            raise subprocess.CalledProcessError(1, [marker], **raw)
        return tables(texts, lambda text: 4)

    monkeypatch.setattr(sdxl, "_measure", measure)
    with pytest.raises(InvalidBrief) as caught:
        operation(snap, LIVE, **PATHS)
    problem = caught.value
    assert type(problem) is InvalidBrief and set(problem.problems) == {"/tokenizers"}
    assert marker not in "".join(traceback.format_exception(problem))
    assert all(marker not in output for output in capsys.readouterr())
    assert problem.__cause__ is None and problem.__context__ is None
    operation(snap, LIVE, **PATHS)
    assert attempts == [1, 1]

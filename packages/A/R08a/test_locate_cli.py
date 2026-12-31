"""找回版本号的非交互入口。标准输入含本机评语，不能出现在诊断中。"""
import io
import json
import sys

import pytest

from packages.A.R08a import locate
from packages.A.R08a.test_iterations import Projects, run, start


def invoke(monkeypatch, capsys, root, raw, expected, *args):
    with monkeypatch.context() as patch:
        patch.setattr(sys, "argv", ["locate", str(root), *args])
        patch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
        assert locate.main() == expected
    out, err = capsys.readouterr()
    if expected:
        assert out == "" and err
    else:
        assert not err
    for value in (str(root), "private-note", "Traceback", "reviewer"):
        assert value not in out + err
    return out, err


def request(pid, item):
    return dict(project_id=pid, configuration=item[0], run_id=item[1],
                attempt_no=1, parent=None, reason="核对入口", comment="private-note", decision="keep")


def encode(body):
    return json.dumps(body, ensure_ascii=False).encode()


def test_query_only_before_after_and_revoked(tmp_path, monkeypatch, capsys):
    history, pid = start(tmp_path)
    item = run(history, pid)
    body = request(pid, item)
    raw = encode(body)
    _, err = invoke(monkeypatch, capsys, tmp_path, raw, 2)
    assert "REF_MISSING" in err and not history.tree(pid)
    version = history.save(pid, *item[:2], decision="keep", reason="核对入口", comment="private-note")
    before = history.tree(pid)
    original = Projects.__init__

    def readonly(self, root, **kwargs):
        assert kwargs == {"read_only": True}
        original(self, root, **kwargs)
        with self.engine.connect() as db:
            assert db.exec_driver_sql("PRAGMA query_only").scalar_one() == 1

    monkeypatch.setattr(Projects, "__init__", readonly)
    out, _ = invoke(monkeypatch, capsys, tmp_path, raw, 0)
    assert out == version + "\n"
    assert invoke(monkeypatch, capsys, tmp_path, b"\xef\xbb\xbf" + raw, 0)[0] == out
    invoke(monkeypatch, capsys, tmp_path, encode(dict(body, decision="reject")), 2)
    assert history.tree(pid) == before
    history.flow.archive.revoke(pid, item[2][0]["asset_id"])
    _, err = invoke(monkeypatch, capsys, tmp_path, raw, 2)
    assert "AUTH_DENIED" in err


def test_bad_input_never_opens_store(tmp_path, monkeypatch, capsys):
    data = request("prj_" + "1"*24, ("a"*64, "run_" + "a"*24))
    raw = encode(data)

    def forbidden(*args, **kwargs):
        pytest.fail("不得打开项目库")

    monkeypatch.setattr(Projects, "__init__", forbidden)
    for bad in (raw[:-1] + b',"decision":"keep"}', raw + raw, b"[]", b"\xff", b"{}",
                b"["*1500 + b"]"*1500, raw + b" "*65536, raw.replace(b"null", b"NaN"),
                encode(dict(data, owner="reviewer")), encode(dict(data, parent=False)),
                encode(dict(data, attempt_no=True)), encode(dict(data, reason=["private-note"])),
                encode(dict(data, project_id="../reviewer")), encode(dict(data, run_id="")),
                encode(dict(data, decision="other")), encode(dict(data, comment="a\nprivate-note"))):
        invoke(monkeypatch, capsys, tmp_path, bad, 2)
    invoke(monkeypatch, capsys, tmp_path, raw, 2, "private-note")
    assert not list(tmp_path.iterdir())


def test_terminal_does_not_wait_for_input(monkeypatch, capsys, tmp_path):
    class Terminal:
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdin", Terminal())
    monkeypatch.setattr(sys, "argv", ["locate", str(tmp_path)])
    assert locate.main() == 2
    assert not capsys.readouterr().out


def test_invalid_store_does_not_create_database(tmp_path, monkeypatch, capsys):
    raw = encode(request("prj_" + "1"*24, ("a"*64, "run_" + "a"*24)))
    invoke(monkeypatch, capsys, tmp_path, raw, 2)
    assert not list(tmp_path.iterdir())
    db = tmp_path / "archflow.db"
    db.write_bytes(b"private-note")
    invoke(monkeypatch, capsys, tmp_path, raw, 2)
    assert db.read_bytes() == b"private-note"

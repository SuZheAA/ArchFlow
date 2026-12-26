import json
import sys

import pytest

from packages.A.R08a.history import History
from packages.A.R08a.test_iterations import run, save, start
from packages.A.R17c.reopen import Version, main


@pytest.mark.parametrize("dated", [False, True])
def test_decision_comes_from_selected_node(tmp_path, monkeypatch, capsys, dated):
    h, pid = start(tmp_path)
    item = run(h, pid)
    first = save(h, pid, item)
    other = save(h, pid, item, first, "reject")
    stamps = {first: "2026-12-27T00:10:00.000001Z", other: "2026-12-27T00:12:00.000001Z"}
    original = History.trace

    def trace(self, project, version):
        chain = original(self, project, version)
        for node in chain:
            if dated:
                node["recorded_at"] = stamps[node["version_id"]]
            else:
                node.pop("recorded_at", None)
        return chain

    monkeypatch.setattr(History, "trace", trace)
    monkeypatch.setattr(sys, "argv", ["reopen", str(tmp_path), pid, other, first])
    main()
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 2
    for row, vid, choice in zip(rows, (other, first), ("reject", "keep")):
        for state in [row, Version(h.flow, pid, vid).read()]:
            assert state["version"] == vid and state["decision"] == choice
            assert state["recorded_at"] == (stamps[vid] if dated else None)
            assert not {"reason", "comment", "parent", "chain"} & state.keys()
            assert "调整光影" not in json.dumps(state, ensure_ascii=False)

"""同尺寸不同原件、同字节不同登记、同输出不同父版。仅合成模拟。"""
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from packages.A.R04c.test_workflow import fx
from packages.A.R08a.test_iterations import start, run, save
from packages.A.R16b.projects import ProjectError
from packages.A.R17b.studio_versions import _verify_parent
from packages.A.R17c.reopen import Version


def sources(root):
    history, pid = start(root)
    main = run(history, pid)
    a = save(history, pid, main)
    # 同样的投影和像素，另一次导出明确记录方向 1，原始文件字节不同。
    png = fx.png
    with patch.object(fx, "png", lambda im: png(im, 1)):
        other = run(history, pid, 13)
    b = save(history, pid, other)
    repeated = run(history, pid, 17)
    c = save(history, pid, repeated)
    child = run(history, pid, 19, main[2])
    d = save(history, pid, child, a)
    e = save(history, pid, child, c)
    return history, pid, main[0], [Version(history.flow, pid, vid) for vid in (a, b, c, d, e)]


def test_source_comparison_and_resume(tmp_path):
    history, pid, key, versions = sources(tmp_path)
    try:
        a, b, c, d, e = versions
        originals = [v.restore()["images"]["original"] for v in (a, b, c)]
        assert len({r["asset_id"] for r, _ in originals}) == 3
        assert originals[0][0]["pixel_size"] == originals[1][0]["pixel_size"]
        assert originals[0][1] != originals[1][1] and originals[0][1] == originals[2][1]
        with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
            a.compare(b)
        assert a.compare(c)["same"]["normalized"]
        assert d.restore()["images"]["output"] == e.restore()["images"]["output"]
        assert all(d.compare(e)["same"].values()) and d.version != e.version
        for v, parent in ((d, a), (e, c)):
            assert [n["version_id"] for n in history.trace(pid, v.version)] == [parent.version, v.version]
        for v in (a, d):
            assert _verify_parent(history.flow, pid, key, v.version)["version"] == v.version
        for v in (b, c, e):
            with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
                _verify_parent(history.flow, pid, key, v.version)
        history.flow.archive.revoke(pid, originals[2][0]["asset_id"])
        for op in (e.restore, lambda: d.compare(e), lambda: e.compare(d)):
            with pytest.raises(ProjectError):
                op()
        assert d.restore()["version"] == d.version
        assert a.compare(d)["same"]["normalized"]
    finally:
        history.ws.store.engine.dispose()


if __name__ == "__main__":
    from packages.A.R17b.check_browser import serve

    with tempfile.TemporaryDirectory() as temp:
        h, _, _, panels = sources(Path(temp))
        try:
            serve(panels, "check_sources.mjs")
        finally:
            h.ws.store.engine.dispose()

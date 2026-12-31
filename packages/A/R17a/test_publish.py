"""临时库中检查配置刷盘、发布和同键重交。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from threading import Barrier

import pytest

from packages.A.R16b.projects import ProjectError
from packages.A.R16c import archive
from packages.A.R16f.adapters import LINE
from packages.A.R17a.test_configuration import sample


def inventory(folder):
    return {p.name: (p.stat().st_ino, p.stat().st_nlink, p.read_bytes()) for p in folder.iterdir()}


def update_rights(c, pid, aid, **changes):
    with c.archive.ws.store.engine.begin() as db:
        row = c.archive._get(db, pid, aid)
        row["rights"].update(changes)
        db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=? AND project_id=?",
                           (json.dumps(row), aid, pid))


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("change,code", [
    ("archive", "PROJECT_ARCHIVED"), ("text", "PROJECT_ARCHIVED"),
    ("original", "AUTH_DENIED"), ("normalized", "AUTH_DENIED"),
    ("record", "VERSION_STALE"),
])
def test_change_during_flush(sample, monkeypatch, existing, change, code):
    c, pid, bid, view = sample
    ws = c.archive.ws
    folder = ws.scope(pid, "tasks")
    args = pid, bid, 1, LINE, {"seed": 19}, None if change == "text" else view["source_view_id"]
    previous = c.save(*args) if existing else None
    before = inventory(folder)
    flush = os.fsync
    seen = []

    def change_after_flush(fd):
        flush(fd)
        if seen:
            return
        seen.append(True)
        normalized = view["normalization"]["asset_id"]
        if change in ("archive", "text"):
            ws.update(pid, archive=True, expected=ws.open(pid)["updated_at"])
        elif change == "record":
            update_rights(c, pid, normalized, authorization_ref="变更后的许可")
        else:
            c.archive.revoke(pid, view["asset_id"] if change == "original" else normalized)

    monkeypatch.setattr(os, "fsync", change_after_flush)
    with pytest.raises(ProjectError, match=code):
        c.save(*args)
    assert seen and inventory(folder) == before
    if previous:
        assert not c.history(pid, previous)["executable"]


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("role", ["original", "normalized"])
def test_expiry_at_link(sample, monkeypatch, existing, role):
    c, pid, bid, view = sample
    folder = c.archive.ws.scope(pid, "tasks")
    aid = (view if role == "original" else view["normalization"])["asset_id"]
    until = "2036-01-01T00:00:00Z"
    update_rights(c, pid, aid, expires_at=until)
    args = pid, bid, 1, LINE, {"seed": 7}, view["source_view_id"]
    if existing:
        c.save(*args)
    before = inventory(folder)

    class Clock(datetime):
        expired = False

        @classmethod
        def now(cls, tz=None):
            if cls.expired:
                return datetime.fromisoformat(until).astimezone(tz)
            return datetime.now(tz)

    link = os.link

    def delayed(src, dst):
        try:
            return link(src, dst)
        finally:
            Clock.expired = True

    monkeypatch.setattr(archive, "datetime", Clock)
    monkeypatch.setattr(os, "link", delayed)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        c.save(*args)
    assert Clock.expired and inventory(folder) == before


def test_two_writers_same_config(sample, monkeypatch):
    c, pid, bid, view = sample
    folder = c.archive.ws.scope(pid, "tasks")
    both = Barrier(2, timeout=10)
    flush = os.fsync

    def sync(fd):
        flush(fd)
        both.wait()

    monkeypatch.setattr(os, "fsync", sync)
    with ThreadPoolExecutor(max_workers=2) as pool:
        writers = [pool.submit(c.save, pid, bid, 1, LINE, {"seed": 11}, view["source_view_id"])
                   for _ in range(2)]
        first, second = (writer.result(timeout=20) for writer in writers)
    assert first == second and c.load(pid, first)["mode"] == "simulated"
    path, = folder.iterdir()
    assert path.name == first + ".json" and path.stat().st_nlink == 1


def test_corrupt_existing_is_never_replaced(sample):
    c, pid, bid, _ = sample
    args = pid, bid, 1, LINE, {}
    key = c.save(*args)
    folder = c.archive.ws.scope(pid, "tasks")
    (folder / (key + ".json")).write_bytes(b"corrupt")
    before = inventory(folder)
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        c.save(*args)
    assert inventory(folder) == before


def test_changed_file_at_link_not_removed(sample, monkeypatch):
    c, pid, bid, _ = sample
    folder = c.archive.ws.scope(pid, "tasks")
    link = os.link

    def replaced(src, dst):
        link(src, dst)
        dst.unlink()
        dst.write_bytes(b"other")

    monkeypatch.setattr(os, "link", replaced)
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        c.save(pid, bid, 1, LINE, {})
    path, = folder.iterdir()
    assert path.suffix == ".json" and path.read_bytes() == b"other"

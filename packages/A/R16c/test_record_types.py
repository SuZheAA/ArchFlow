"""同一登记的在线读取和只读副本核对必须一致。"""
import json
from pathlib import Path

import pytest

from packages.A.R16b.projects import Projects, ProjectError
from packages.A.R16c.audit import inspect_originals
from packages.A.R16c.test_archive import picture, vault


def changed(row, kind):
    raw = json.dumps(row)
    if kind == "blob":
        return raw.encode("utf-8")
    if kind == "same_key":
        return '{"role":"original",' + raw[1:]
    if kind == "escaped_key":
        return r'{"\u0072ole":"original",' + raw[1:]
    if kind == "nested":
        return raw.replace('"pixel_size": {', '"pixel_size": {"width": 51,', 1)
    if kind == "length":
        row["byte_length"] = float(row["byte_length"])
    elif kind in ("width", "height"):
        row["pixel_size"][kind] = float(row["pixel_size"][kind])
    elif kind == "orientation":
        row["exif_orientation"] = 1.0
    else:
        raise AssertionError(kind)
    return json.dumps(row)


@pytest.mark.parametrize("kind", ["blob", "same_key", "escaped_key", "nested", "length",
                                  "width", "height", "orientation"])
def test_ambiguous_asset_is_not_used_or_rewritten(vault, tmp_path, monkeypatch, kind):
    archive, pid = vault
    pixels = picture()
    try:
        row = archive.add(pid, pixels, "原图.png", "合成", "本机")
        aid = row["asset_id"]
        other = archive.add(pid, pixels, "另图.png", "合成", "本机")
        raw = changed(row, kind)
        engine = archive.ws.store.engine
        with engine.begin() as db:
            assert db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=?", (raw, aid)).rowcount == 1
        opened = []
        orig = Path.open

        def track(path, *args, **kwargs):
            if path.name == aid:
                opened.append(True)
            return orig(path, *args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(Path, "open", track)
            for op in (lambda: archive.list(pid), lambda: archive.read(pid, aid), lambda: archive.revoke(pid, aid)):
                with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
                    op()
            assert archive.read(pid, other["asset_id"])[1] == pixels
            reader = Projects(tmp_path, read_only=True)
            try:
                report = inspect_originals(reader.for_owner("local"), pid)
                assert report["issues"] == [{"asset_id": aid, "code": "INVALID_RECORD"}]
                assert report["verified_originals"] == 1
            finally:
                reader.engine.dispose()
            assert not opened
        with engine.connect() as db:
            assert db.exec_driver_sql("SELECT record FROM assets WHERE asset_id=?", (aid,)).scalar_one() == raw
        assert (archive.ws.scope(pid, "files") / aid).read_bytes() == pixels
    finally:
        archive.ws.store.engine.dispose()


def test_formatted_archive_is_unchanged(vault):
    archive, pid = vault
    try:
        row = archive.add(pid, picture(), "画幅.png", "原创", "本机")
        raw = json.dumps(row, ensure_ascii=False, sort_keys=True, indent=2)
        with archive.ws.store.engine.begin() as db:
            assert db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=?",
                                      (raw, row["asset_id"])).rowcount == 1
        assert archive.list(pid) == [row]
        assert archive.read(pid, row["asset_id"]) == (row, picture())
        assert archive.revoke(pid, row["asset_id"])["rights"]["revoked_at"]
    finally:
        archive.ws.store.engine.dispose()


@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("operation", ["list", "read", "revoke", "id"])
def test_invalid_text_is_a_bad_registration(vault, operation, archived):
    archive, pid = vault
    engine = archive.ws.store.engine
    try:
        bad = archive.add(pid, picture(), "甲.png", "自制", "本机")["asset_id"]
        good = archive.add(pid, picture(), "乙.png", "自制", "本机")["asset_id"]
        if archived:
            archive.ws.update(pid, expected=archive.ws.open(pid)["updated_at"], archive=True)
        with engine.begin() as db:
            statement = ("UPDATE assets SET asset_id=CAST(x'ff' AS TEXT) WHERE asset_id=?" if operation == "id"
                         else "UPDATE assets SET record=CAST(x'ff' AS TEXT) WHERE asset_id=?")
            assert db.exec_driver_sql(statement, (bad,)).rowcount == 1
        sql = "SELECT hex(asset_id),hex(record) FROM assets ORDER BY rowid"
        with engine.connect() as db:
            snapshot = db.exec_driver_sql(sql).all()
        with pytest.raises(ProjectError, match="STATE_INCONSISTENT"):
            if operation in ("list", "id"):
                archive.list(pid)
            elif operation == "read":
                archive.read(pid, bad)
            else:
                archive.revoke(pid, bad)
        assert archive.read(pid, good)[1] == picture()
        with engine.connect() as db:
            assert db.exec_driver_sql(sql).all() == snapshot
    finally:
        engine.dispose()


@pytest.mark.parametrize("fmt,orientation", [("PNG", None), ("JPEG", 6), ("WEBP", 1)])
@pytest.mark.parametrize("field", ["width", "height", "orientation", "media"])
def test_bytes_disagree_with_registration(vault, tmp_path, fmt, orientation, field):
    from io import BytesIO
    from PIL import Image

    archive, pid = vault
    raw = BytesIO()
    exif = Image.Exif()
    if orientation is not None:
        exif[274] = orientation
    with Image.new("RGB", (19, 13), "red") as image:
        image.save(raw, fmt, **({"exif": exif} if orientation is not None else {}))
    original = archive.add(pid, raw.getvalue(), "样图", "自制", "本机")
    aid = original["asset_id"]
    assert original["exif_orientation"] == orientation
    changed = json.loads(json.dumps(original))
    if field in ("width", "height"):
        changed["pixel_size"][field] += 1
    elif field == "orientation":
        changed["exif_orientation"] = None if orientation is not None else 1
    else:
        changed["media_type"] = "image/jpeg" if fmt == "PNG" else "image/png"
    reader = Projects(tmp_path, read_only=True).for_owner("local")
    try:
        for row in (changed, original):
            with archive.ws.store.engine.begin() as db:
                assert db.exec_driver_sql(
                    "UPDATE assets SET record=? WHERE project_id=? AND asset_id=?",
                    (json.dumps(row), pid, aid)).rowcount == 1
            report = inspect_originals(reader, pid)
            if row is changed:
                assert report["issues"] == [{"asset_id": aid, "code": "INVALID_RECORD"}]
                assert report["verified_originals"] == 0
                with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
                    archive.read(pid, aid)
            else:
                assert report["issues"] == [] and report["verified_originals"] == 1
                assert archive.read(pid, aid) == (original, raw.getvalue())
    finally:
        reader.store.engine.dispose()


def test_revoke_during_metadata_check(vault, monkeypatch):
    from packages.A.R16c import archive as module

    archive, pid = vault
    aid = archive.add(pid, picture(), "样图", "自制", "本机")["asset_id"]
    verify = module._check_image_metadata

    def revoke(stream, row):
        verify(stream, row)
        archive.revoke(pid, aid)

    monkeypatch.setattr(module, "_check_image_metadata", revoke)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        archive.read(pid, aid)


def test_unreadable_image_with_matching_digest(vault, tmp_path):
    from hashlib import sha256

    archive, pid = vault
    row = archive.add(pid, picture(), "样图", "自制", "本机")
    aid = row["asset_id"]
    raw = bytes(row["byte_length"])
    (archive.ws.scope(pid, "files") / aid).write_bytes(raw)
    row["sha256"] = sha256(raw).hexdigest()
    with archive.ws.store.engine.begin() as db:
        assert db.exec_driver_sql(
            "UPDATE assets SET record=? WHERE project_id=? AND asset_id=?",
            (json.dumps(row), pid, aid)).rowcount == 1
    with pytest.raises(ProjectError, match="SOURCE_MISMATCH"):
        archive.read(pid, aid)
    reader = Projects(tmp_path, read_only=True).for_owner("local")
    try:
        report = inspect_originals(reader, pid)
        assert report["issues"] == [{"asset_id": aid, "code": "INVALID_RECORD"}]
    finally:
        reader.store.engine.dispose()


@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("reference", ["\u200b", " \ufeff\u2060　", "\u200c\u200d"])
def test_empty_display_reference_blocks_file_access(vault, tmp_path, monkeypatch, reference, archived):
    archive, pid = vault
    engine = archive.ws.store.engine
    try:
        pixels = picture()
        row = archive.add(pid, pixels, "合成.png", "测试", "本机")
        aid = row["asset_id"]
        valid = archive.add(pid, pixels, "对照.png", "测试", "授权\u200b甲")
        row["rights"]["authorization_ref"] = reference
        raw = json.dumps(row)
        with engine.begin() as db:
            assert db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=?", (raw, aid)).rowcount == 1
        if archived:
            archive.ws.update(pid, expected=archive.ws.open(pid)["updated_at"], archive=True)
        original = Path.open

        def guard(path, *args, **kwargs):
            if path.name == aid:
                pytest.fail("凭证引用无可见内容时不得打开文件")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", guard)
        with pytest.raises(ProjectError, match="AUTH_DENIED"):
            archive.read(pid, aid)
        with pytest.raises(ProjectError, match="AUTH_DENIED"):
            archive.confirm_read(pid, aid, row)
        assert archive.read(pid, valid["asset_id"]) == (valid, pixels)
        reader = Projects(tmp_path, read_only=True)
        try:
            report = inspect_originals(reader.for_owner("local"), pid)
            assert report["verified_originals"] == 1
            assert report["issues"] == [{"asset_id": aid, "code": "AUTH_DENIED"}]
        finally:
            reader.engine.dispose()
        with engine.connect() as db:
            assert db.exec_driver_sql("SELECT record FROM assets WHERE asset_id=?", (aid,)).scalar_one() == raw
    finally:
        engine.dispose()

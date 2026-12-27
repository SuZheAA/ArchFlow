from io import BytesIO
from hashlib import sha256
import pytest
from PIL import Image
import httpx
from fastapi import FastAPI
import sqlalchemy as sa

from packages.A.R16b.projects import Projects, ProjectError
from packages.A.R16b import routes
from packages.A.R16c.archive import Archive, MIGRATIONS, install


@pytest.fixture
def vault(tmp_path):
    store = Projects(tmp_path)
    store.migrate()
    store.migrate(extensions=[MIGRATIONS])
    store.migrate(extensions=[MIGRATIONS], rollback=True, target="0001")
    store.migrate(extensions=[MIGRATIONS])
    ws = store.for_owner("local")
    return Archive(ws), ws.create("宅")["project_id"]


def picture(fmt="PNG"):
    buf = BytesIO()
    Image.new("RGB", (19, 13), "red").save(buf, fmt)
    return buf.getvalue()


@pytest.mark.parametrize("archived", [False, True])
def test_read_only_revoke(vault, tmp_path, archived):
    writer, pid = vault
    asset = writer.add(pid, picture(), "test.png", "自制", "local")
    aid = asset["asset_id"]
    if archived:
        writer.ws.update(pid, archive=True, expected=writer.ws.open(pid)["updated_at"])
    reader = Archive(Projects(tmp_path, read_only=True).for_owner("local"))
    with pytest.raises(ProjectError, match="READ_ONLY"):
        reader.revoke(pid, aid)
    assert reader.read(pid, aid)[0] == asset
    assert writer.revoke(pid, aid)["rights"]["revoked_at"]
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        reader.read(pid, aid)


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_reopen(vault, fmt):
    a, p = vault
    raw = picture(fmt)
    one, two = [a.add(p, raw, "相同图", "自绘", "LOCAL") for _ in range(2)]
    assert one["asset_id"] != two["asset_id"]
    assert two["sha256"] == sha256(raw).hexdigest()
    store = Projects(a.ws.store.root)
    store.migrate(extensions=[MIGRATIONS])
    reopened = Archive(store.for_owner("local"))
    assert reopened.read(p, one["asset_id"]) == (one, raw)
    with pytest.raises(ProjectError, match="REF_MISSING"):
        a.read(a.ws.create("另")["project_id"], one["asset_id"])
    with pytest.raises(ProjectError, match="PROJECT_NOT_FOUND"):
        Archive(store.for_owner("other")).list(p)
    with pytest.raises(RuntimeError, match="非空"):
        store.migrate(extensions=[MIGRATIONS], rollback=True, target="0001")
    a.revoke(p, one["asset_id"])
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        a.read(p, one["asset_id"])
    (a.ws.scope(p, "files") / two["asset_id"]).write_bytes(raw[::-1])
    with pytest.raises(ProjectError, match="DIGEST"):
        a.read(p, two["asset_id"])


def test_errors(vault):
    a, p = vault
    for raw, name, auth, exp, err in [
        (b"tiff", "a", "ok", None, "FORMAT_UNSUPPORTED"),
        (picture()[:25], "a", "ok", None, "IMAGE_CORRUPT"),
        (picture(), "a", "", None, "AUTH_DENIED"),
        (picture(), "a", "ok", "2020-01-01T00:00:00Z", "AUTH_DENIED"),
        (picture(), "../x", "ok", None, "INVALID_NAME")
    ]:
        with pytest.raises(ProjectError, match=err):
            a.add(p, raw, name, "自绘", auth, exp)
    with a.ws.store.engine.begin() as db:
        db.exec_driver_sql("CREATE TRIGGER fail BEFORE INSERT ON assets BEGIN "
                           "SELECT RAISE(ABORT,'fail'); END")
    with pytest.raises(sa.exc.IntegrityError):
        a.add(p, picture(), "x", "自绘", "ok")
    assert a.list(p) == [] and not list(a.ws.scope(p, "files").iterdir())


@pytest.mark.anyio
async def test_web(vault):
    a, p = vault
    app = FastAPI()
    routes.install(app, a.ws.store, "local")
    install(app, a)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://testserver", follow_redirects=True) as client:
        url = "/api/projects/" + p + "/assets"
        assert (await client.post(url, content=picture())).status_code == 403
        h = {"x-local-use": "allowed", "x-filename": "self.png", "x-rights-ref": "own", "x-source": "test"}
        # 其他授权元数据完整，只缺少或拒绝本机使用，不能落盘。
        for value in (None, "denied"):
            headers = dict(h)
            if value is None:
                del headers["x-local-use"]
            else:
                headers["x-local-use"] = value
            denied = await client.post(url, content=picture(), headers=headers)
            assert denied.status_code == 403 and denied.json()["detail"] == "AUTH_DENIED"
            assert not a.list(p) and not any(a.ws.scope(p, "files").iterdir())
        a.limit = 2
        assert (await client.post(url, content=picture(), headers=h)).json()["detail"] == "IMAGE_TOO_LARGE"
        a.limit = 2000
        aid = (await client.post(url, content=picture(), headers=h)).json()["asset_id"]
        assert (await client.get(url + "/" + aid)).content == picture()


@pytest.mark.anyio
async def test_multiframe_and_limits(vault):
    a, p = vault
    app = FastAPI()
    routes.install(app, a.ws.store, "local")
    install(app, a)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://testserver", follow_redirects=True) as client:
        h = {"x-local-use": "allowed", "x-filename": "test.jpg", "x-source": "draw", "x-rights-ref": "own"}
        for fmt in ("MPO", "PNG"):
            out = BytesIO()
            Image.new("RGB", (24, 24), "red").save(out, fmt, save_all=True,
                                                    append_images=[Image.new("RGB", (24, 24), "blue")])
            raw = out.getvalue()
            with Image.open(BytesIO(raw)) as im:
                assert im.format == fmt and im.n_frames == 2
            result = await client.post("/api/projects/" + p + "/assets", content=raw, headers=h)
            assert 400 <= result.status_code < 500
            assert result.json()["detail"] == "FORMAT_UNSUPPORTED"
        a.pixels = 19 * 13 - 1
        with pytest.raises(ProjectError, match="IMAGE_TOO_LARGE"):
            a.add(p, picture(), "a.png", "自制", "ok")
        assert not a.list(p)
        assert not any(a.ws.scope(p, "files").iterdir())


def test_link_rejected(vault):
    a, p = vault
    aid = a.add(p, picture(), "a.png", "自制", "ok")["asset_id"]
    path = a.ws.scope(p, "files") / aid
    other = a.ws.store.root / "copy"
    other.hardlink_to(path)
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        a.read(p, aid)
    other.unlink()
    path.rename(other)
    try:
        path.symlink_to(other)
    except OSError:
        # Windows 非开发者模式可能没有创建符号链接的权限。
        path.hardlink_to(other)
    with pytest.raises(ProjectError, match="DIGEST_MISMATCH"):
        a.read(p, aid)


def test_archive_keeps_read_and_revocation_only(vault):
    a, pid = vault
    row = a.add(pid, picture(), "x", "自制", "ok")
    a.ws.update(pid, expected=a.ws.open(pid)["updated_at"], archive=True)
    assert a.list(pid) == [row]
    assert a.read(pid, row["asset_id"])[1] == picture()
    with pytest.raises(ProjectError, match="PROJECT_ARCHIVED"):
        a.add(pid, picture(), "x", "自制", "ok")
    with pytest.raises(ProjectError, match="PROJECT_NOT_FOUND"):
        Archive(a.ws.store.for_owner("other")).revoke(pid, row["asset_id"])
    a.revoke(pid, row["asset_id"])
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        a.read(pid, row["asset_id"])


@pytest.mark.parametrize("damage", ["json", "rights", "null", "expiry", "naive", "asset", "project"])
def test_corrupt_record_is_not_read_or_rewritten(vault, damage):
    import json
    a, pid = vault
    raw = picture()
    row = a.add(pid, raw, "原图", "自制", "本机")
    aid = row["asset_id"]
    if damage == "rights":
        del row["rights"]["revoked_at"]
    elif damage == "null":
        row["rights"] = None
    elif damage == "expiry":
        row["rights"]["expires_at"] = "2027-02-31T01:02:03Z"
    elif damage == "naive":
        row["rights"]["expires_at"] = "2030-01-01T00:00:00"
    elif damage == "asset":
        row["asset_id"] = "ast_" + "0" * 24
    elif damage == "project":
        row["project_id"] = "prj_" + "1" * 24
    broken = "{" if damage == "json" else json.dumps(row)
    with a.ws.store.engine.begin() as db:
        db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=?", (broken, aid))
    for op in (lambda: a.read(pid, aid), lambda: a.list(pid), lambda: a.revoke(pid, aid)):
        with pytest.raises(ProjectError, match="SOURCE_MISMATCH|STATE_INCONSISTENT"):
            op()
    with a.ws.store.engine.connect() as db:
        assert db.exec_driver_sql("SELECT record FROM assets").scalar_one() == broken
    assert (a.ws.scope(pid, "files") / aid).read_bytes() == raw


@pytest.mark.parametrize("change", ["revoke", "expired", "replaced", "other"])
def test_while_reading(vault, tmp_path, monkeypatch, change):
    import json
    from pathlib import Path

    writer, pid = vault
    original = picture()
    asset, second = [writer.add(pid, original, "same.png", "自制", "local") for _ in range(2)]
    aid = asset["asset_id"]
    reader = Archive(Projects(tmp_path, read_only=True).for_owner("local"))
    before = Path.read_bytes
    count = []

    def read(path):
        raw = before(path)
        if path.name == aid:
            count.append(True)
            if change in ("revoke", "other"):
                writer.revoke(pid, aid if change == "revoke" else second["asset_id"])
            else:
                updated = json.loads(json.dumps(asset))
                if change == "expired":
                    updated["rights"]["expires_at"] = "2001-01-01T00:00:00Z"
                else:
                    updated["filename"] = "different.png"
                with writer.ws.store.engine.begin() as db:
                    db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=?", (json.dumps(updated), aid))
        return raw

    monkeypatch.setattr(Path, "read_bytes", read)
    if change == "other":
        assert reader.read(pid, aid) == (asset, original)
    else:
        with pytest.raises(ProjectError, match="VERSION_STALE" if change == "replaced" else "AUTH_DENIED"):
            reader.read(pid, aid)
    assert count == [True]


def test_blank_reference_never_opens_asset(vault, monkeypatch):
    import json
    from pathlib import Path

    archive, pid = vault
    asset = archive.add(pid, picture(), "shape.png", "自制", "local")
    aid = asset["asset_id"]
    asset["rights"]["authorization_ref"] = "  "
    with archive.ws.store.engine.begin() as db:
        db.exec_driver_sql("UPDATE assets SET record=? WHERE asset_id=?", (json.dumps(asset), aid))
    before = Path.open

    def guard(path, *args, **kwargs):
        if path.name == aid:
            pytest.fail("读取了缺少授权凭证的文件")
        return before(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        archive.read(pid, aid)

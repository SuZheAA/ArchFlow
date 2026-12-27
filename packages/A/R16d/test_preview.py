from io import BytesIO

from PIL import Image
import pytest

from packages.A.R16b.projects import Projects, ProjectError
from packages.A.R16c.archive import Archive, MIGRATIONS
from packages.A.R16d.preview import render


@pytest.mark.parametrize("orientation", range(1, 9))
def test_orientation(tmp_path, orientation):
    store = Projects(tmp_path)
    store.migrate(extensions=[MIGRATIONS])
    a = Archive(store.for_owner("local"))
    pid = a.ws.create("项目")["project_id"]
    img = Image.new("RGB", (640, 320))
    for n, xy in enumerate([(0, 0), (639, 0), (639, 319), (0, 319)]):
        img.putpixel(xy, (n + 1, 0, 0))
    exif = Image.Exif()
    exif[274] = orientation
    exif[270] = "private"
    buf = BytesIO()
    img.save(buf, "PNG", exif=exif)
    raw = buf.getvalue()
    item = a.add(pid, raw, "x.png", "自制", "local")
    aid = item["asset_id"]
    reopened = Archive(Projects(tmp_path).for_owner("local"))
    for kind, scale in [("thumb", 2), ("full", 1)]:
        row, data = render(reopened, pid, aid, kind)
        view = Image.open(BytesIO(data))
        size = (640, 320) if orientation <= 4 else (320, 640)
        assert view.size == tuple(x // scale for x in size)
        assert row == item and not view.getexif()
        if scale == 1:
            assert view.getpixel((0, 0))[0] == [1, 2, 3, 4, 1, 4, 3, 2][orientation - 1]
    assert a.read(pid, aid)[1] == raw
    a.revoke(pid, aid)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        render(reopened, pid, aid, "thumb")


def test_retry(tmp_path, monkeypatch):
    store = Projects(tmp_path)
    store.migrate(extensions=[MIGRATIONS])
    a = Archive(store.for_owner("local"))
    p = a.ws.create("项目")["project_id"]
    buf = BytesIO()
    Image.new("RGBA", (10, 12)).save(buf, "PNG")
    aid = a.add(p, buf.getvalue(), "a", "自制", "local")["asset_id"]

    def fail(*args):
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(Image.Image, "save", fail)
        with pytest.raises(ProjectError, match="PREVIEW_FAILED"):
            render(a, p, aid, "thumb")
    assert Image.open(BytesIO(render(a, p, aid, "thumb")[1])).mode == "RGBA"
    assert a.read(p, aid)[1] == buf.getvalue()


def test_png16(tmp_path):
    store = Projects(tmp_path)
    store.migrate(extensions=[MIGRATIONS])
    a = Archive(store.for_owner("local"))
    pid = a.ws.create("高位深")["project_id"]
    source = Image.new("I;16", (640, 8))
    for n, value in enumerate((0, 31 * 257, 124 * 257, 65535)):
        source.paste(value, (n * 160, 0, (n + 1) * 160, 8))
    buf = BytesIO()
    source.save(buf, format="PNG")
    raw = buf.getvalue()
    aid = a.add(pid, raw, "depth.png", "自制", "ok")["asset_id"]
    for kind in ("full", "thumb"):
        with Image.open(BytesIO(render(a, pid, aid, kind)[1])) as img:
            for n, value in enumerate((0, 31, 124, 255)):
                assert img.getpixel(((2 * n + 1) * img.width // 8, 1)) == (value,) * 3
    assert a.read(pid, aid)[1] == raw


@pytest.mark.parametrize("kind", ["full", "thumb"])
def test_revoked_during_encoding(tmp_path, monkeypatch, kind):
    store = Projects(tmp_path)
    store.migrate(extensions=[MIGRATIONS])
    writer = Archive(store.for_owner("local"))
    pid = writer.ws.create("住宅")["project_id"]
    buf = BytesIO()
    Image.new("RGB", (390, 280), "teal").save(buf, "PNG")
    aid = writer.add(pid, buf.getvalue(), "test.png", "自制", "local")["asset_id"]
    reader = Archive(Projects(tmp_path, read_only=True).for_owner("local"))
    save = Image.Image.save
    calls = []

    def revoke_after_save(self, *args, **kwargs):
        save(self, *args, **kwargs)
        calls.append(writer.revoke(pid, aid)["rights"]["revoked_at"])

    monkeypatch.setattr(Image.Image, "save", revoke_after_save)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        render(reader, pid, aid, kind)
    assert len(calls) == 1 and calls[0]


@pytest.mark.parametrize("kind", ["full", "thumb"])
def test_expiry_at_encoding_boundary(tmp_path, monkeypatch, kind):
    from datetime import datetime, timedelta, timezone
    from packages.A.R16c import archive

    cutoff = datetime(2031, 3, 1, tzinfo=timezone.utc)

    class Clock(datetime):
        instant = cutoff - timedelta(microseconds=1)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(archive, "datetime", Clock)
    store = Projects(tmp_path)
    store.migrate(extensions=[MIGRATIONS])
    a = Archive(store.for_owner("local"))
    pid = a.ws.create("住宅")["project_id"]
    buf = BytesIO()
    Image.new("RGB", (390, 280), "gray").save(buf, "PNG")
    item = a.add(pid, buf.getvalue(), "test.png", "自制", "local", "2031-03-01T00:00:00Z")
    aid = item["asset_id"]
    assert render(a, pid, aid, kind)[0] == item
    save = Image.Image.save

    def expire_after_save(self, *args, **kwargs):
        save(self, *args, **kwargs)
        Clock.instant = cutoff

    monkeypatch.setattr(Image.Image, "save", expire_after_save)
    with pytest.raises(ProjectError, match="AUTH_DENIED"):
        render(a, pid, aid, kind)
    assert Clock.instant == cutoff

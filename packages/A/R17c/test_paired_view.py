"""离线场景均由本地几何夹具构造，禁止真实推理。"""
import asyncio
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
from json import dumps
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pytest
from PIL import Image

from packages.A.GPU import analysis as qa, weights
from packages.A.GPU.restore_check import manifest
from packages.A.R17b.test_studio import AUTH, client
from packages.A.R17c.paired import reopen
from packages.A.R17c.paired_view import _frame, viewer
from packages.A.R17c.test_paired import archive, build, exported, seal

ROOT = "/api/paired/"


def test_bound_and_read_only(archive):
    folder, target = archive
    args = seal(folder)
    before = manifest(folder)
    app = viewer(*args, 8731, AUTH["X-Preview"])

    async def check():
        async with client(app) as c:
            assert (await c.get(ROOT + "list")).status_code == 403
            c.headers.update(AUTH)
            assert (await c.get(ROOT + "list", headers={"Origin": "https://other.invalid"})).status_code == 403
            rows = (await c.get(ROOT + "list")).json()
            assert len(rows) == 6
            for row in rows:
                url = ROOT + "frame?version=" + row["version"]
                assert (await c.get(url, headers={"X-Preview": "wrong"})).status_code == 403
                assert (await c.get(url + "&batch=new")).status_code == 400
                assert (await c.get(url + "&version=" + row["version"])).status_code == 400
                assert (await c.post(url)).status_code == 405
                response = await c.get(url)
                assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
                item = response.json()
                assert set(item) == {"version", "arm", "repeat", "sha256", "source", "result", "layer",
                                     "seed", "steps", "seconds", "allocated_mib", "valid_seconds", "pins", "recipe",
                                     "preview_sha256"}
                fields = [row["version"], row["output_sha256"], item["source"], item["result"], item["layer"]]
                if row["arm"] == "D":
                    fields.append([[point["x"], point["y"], point["gray"]] for point in item["pins"]])
                payload = dumps(fields, separators=(",", ":")).encode("ascii")
                assert item["preview_sha256"] == sha256(payload).hexdigest()
                recipe = item["recipe"]
                config = qa.config(qa.HERE / "technical.json")
                ids = {r["repo"]: r["repo"] + "@" + r["revision"] for r in weights.files()}
                mode = {"C": "canny", "D": "depth"}.get(row["arm"])
                branch = dict(model=ids["diffusers/controlnet-" + mode + "-sdxl-1.0"],
                              **config["control"]) if mode else None
                assert recipe == dict(base=ids["stabilityai/stable-diffusion-xl-base-1.0"],
                                      prompt_version=qa.CONFIG_SHA, control=branch,
                                      planned_steps=20, scheduler="EulerDiscreteScheduler",
                                      strength=0.6, guidance=5)
                assert item["steps"] == 12
                if row["arm"] == "D":
                    near, far = item["pins"]
                    assert near["gray"] == 255 and far == dict(x=180, y=150, gray=99)
                else:
                    assert item["pins"] is None
                assert item["version"] == row["version"] and item["sha256"] == row["output_sha256"]
                assert item["seed"] == 42 and 0 < item["valid_seconds"] <= 900

                def decode(key):
                    with Image.open(BytesIO(b64decode(item[key], validate=True))) as image:
                        return np.array(image)

                src = folder / "inputs"

                def pixels(path):
                    with Image.open(path) as image:
                        return np.array(image)

                name = row["arm"] + "-" + row["repeat"] + ".png"
                assert np.array_equal(decode("source"), pixels(src / "input.png"))
                assert np.array_equal(decode("result"), pixels(target / name))
                if row["arm"] == "N":
                    assert item["layer"] is None
                else:
                    layer = decode("layer")
                    if row["arm"] == "C":
                        assert np.array_equal(layer[:, :, 3], pixels(src / "canny.png"))
                        assert (layer[:, :, :3] == [235, 35, 47]).all()
                    else:
                        assert np.array_equal(layer[:, :, 3], pixels(src / "mask.png"))
                        assert np.array_equal(layer[:, :, 0], pixels(src / "depth.png"))
            assert manifest(folder) == before
            for bad in ["", "0" * 64, rows[0]["version"][:12]]:
                denied = await c.get(ROOT + "frame?version=" + bad)
                assert denied.status_code == 409 and not denied.content
            (target / "N-cold.png").unlink()
            for path in [url, ROOT + "list"]:
                denied = await c.get(path)
                assert denied.status_code == 409 and not denied.content

    asyncio.run(check())


@pytest.mark.parametrize("case", ["reversed", "background", "missing", "convention", "value", "mm"])
def test_pins_are_bound_to_input(archive, case):
    root, _ = archive
    args = seal(root)
    key = reopen(*args)[4]["version"]
    item = reopen(*args, key)
    source = item["source"]
    pins = source["depth_pins"]
    if case == "reversed":
        pins.reverse()
    elif case == "background":
        pins[0][:2] = [0, 0]
    elif case == "missing":
        source.pop("depth_pins")
    elif case == "convention":
        source["depth_map"] = "unknown"
    elif case == "value":
        pins[1][2] += 1
    else:
        pins[0][3] = 0
    with pytest.raises(ValueError):
        _frame(item)


def test_invalid_batch_never_advertised(archive, monkeypatch, capsys):
    from packages.A.R17c.paired_view import main

    root, folder = archive
    args = seal(root)
    (folder / "counts.json").unlink()
    monkeypatch.setattr("sys.argv", ["paired_view", *map(str, args)])
    monkeypatch.setattr("packages.A.R17c.paired_view.token_urlsafe", lambda _: "test")
    monkeypatch.setattr("uvicorn.Server.run", lambda *a, **kw: pytest.fail("不得启动服务"))
    with pytest.raises(SystemExit) as exc:
        main()
    logs = capsys.readouterr()
    assert exc.value.code == 2 and not logs.out and str(root) not in logs.err


def test_list_detects_failure_after_frame(archive):
    # 仅在临时合成副本中模拟解码期间出现的失败标记。
    root, output = archive
    app = viewer(*seal(root), port=8731, token=AUTH["X-Preview"])

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            rows = (await c.get(ROOT + "list")).json()
            for row in rows[:2]:
                assert (await c.get(ROOT + "frame?version=" + row["version"])).status_code == 200
            with (output / "failure.json").open("xb") as f:
                f.write(b"{}")
            response = await c.get(ROOT + "list")
            assert response.status_code == 409 and not response.content

    asyncio.run(check())


@pytest.mark.parametrize("change", ["failure", "manifest", "peer"])
def test_change_during_encoding(archive, monkeypatch, change):
    from packages.A.R17c import paired_view

    root, folder = archive
    args = seal(root)
    app = viewer(*args, port=8731, token=AUTH["X-Preview"])
    path = {"failure": folder / "failure.json", "manifest": args[1],
            "peer": folder / "C-warm.png"}[change]
    original = path.read_bytes() if path.exists() else None
    encode = paired_view._png
    changed = False

    def altered(image):
        nonlocal changed
        data = encode(image)
        if not changed:
            changed = True
            path.write_bytes(b"{}")
        return data

    monkeypatch.setattr(paired_view, "_png", altered)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            index = (await c.get(ROOT + "list")).json()
            url = ROOT + "frame?version=" + index[4]["version"]
            response = await c.get(url)
            assert changed and response.status_code == 409 and not response.content
            if original is None:
                path.unlink()
            else:
                path.write_bytes(original)
            assert (await c.get(ROOT + "list")).json() == index
            assert (await c.get(url)).json()["version"] == index[4]["version"]

    asyncio.run(check())


if __name__ == "__main__":
    import sys
    import os
    import secrets
    import socket
    import subprocess
    import threading
    import time

    import uvicorn

    if sys.argv[1:] not in ([], ["--publication"]):
        raise SystemExit(2)
    script = "publication_check.mjs" if sys.argv[1:] else "paired_check.mjs"
    with TemporaryDirectory() as directory, socket.socket() as sock:
        args = seal(build(Path(directory) / "restore"))
        before = manifest(args[0])
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        token = secrets.token_urlsafe(32)
        app = viewer(*args, port=port, token=token)
        service = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="error", proxy_headers=False))
        thread = threading.Thread(target=service.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if service.started:
                    break
                time.sleep(.1)
            assert service.started
            subprocess.run(["node", str(Path(__file__).with_name(script)), str(port)],
                           env=dict(os.environ, PREVIEW_TOKEN=token), check=True, timeout=100)
        finally:
            service.should_exit = True
            thread.join(8)
        assert not thread.is_alive() and manifest(args[0]) == before


def test_partial_telemetry_rejects_other_frame(archive):
    from packages.A.R17c.test_paired import _digest, replace_attempt

    root, folder = archive
    replace_attempt(folder, lambda rows: rows[-1].update(total_s=True))
    args = seal(root)
    # 最后一行错误时，即使请求第一幅图也不返回内容。
    digest = qa.sha((folder / "N-cold.png").read_bytes())
    version = _digest(["paired-v1", args[2], "paired", "N", "cold", digest])
    app = viewer(*args, 8731, AUTH["X-Preview"])

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            for path in ("list", "frame?version=" + version):
                response = await c.get(ROOT + path)
                assert response.status_code == 409 and not response.content

    asyncio.run(check())

"""离线场景均由本地几何夹具构造，禁止真实推理。"""
import asyncio
from base64 import b64decode
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from packages.A.GPU.restore_check import manifest
from packages.A.R17b.test_studio import AUTH, client
from packages.A.R17c.paired_view import viewer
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
                                     "seed", "steps", "seconds", "allocated_mib", "valid_seconds"}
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


if __name__ == "__main__":
    import os
    import secrets
    import socket
    import subprocess
    import threading
    import time

    import uvicorn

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
            subprocess.run(["node", str(Path(__file__).with_name("paired_check.mjs")), str(port)],
                           env=dict(os.environ, PREVIEW_TOKEN=token), check=True, timeout=100)
        finally:
            service.should_exit = True
            thread.join(8)
        assert not thread.is_alive() and manifest(args[0]) == before

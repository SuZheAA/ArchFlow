"""校样长度预览只核对已点名的配置，不受理外部提示、文件或解释器。"""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from packages.A.R02b import sdxl
from packages.A.R08a.history import MIGRATIONS
from packages.A.R16e.jobs import Jobs
from packages.A.R17b.studio import studio
from packages.A.R17b.test_studio import AUTH, client
from packages.A.R17b.test_studio_templates import setup_project

PATHS = (Path("fixture-python"), Path("fixture-model"))
URL = "/api/studio/lengths"


def fake(python, model, texts):
    assert (python, model) == PATHS
    return {sub: [[49406] + [1] * (76 if "水彩画" in t and sub == "tokenizer_2" else 75) + [49407]
                  for t in texts] for sub in ("tokenizer", "tokenizer_2")}


def test_lengths_opt_in_and_binding(tmp_path, monkeypatch):
    flow, pid, keys, alt = setup_project(tmp_path)
    jobs = Jobs(flow.archive.ws)
    before = jobs.list(pid)
    invoked = []

    def measure(*args):
        invoked.append(True)
        return fake(*args)

    monkeypatch.setattr(sdxl, "_measure", measure)
    default = studio(flow, pid, keys, 8731, AUTH["X-Preview"])
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"],
                 also_configurations=[(keys[0], alt)], length_paths=PATHS)

    async def check():
        body = dict(source=2, configuration=alt)
        async with client(default) as c:
            c.headers.update(AUTH)
            assert "length_preview" not in (await c.get("/api/studio/source?index=0")).json()
            assert (await c.post(URL, json=body)).status_code == 404
        async with client(app) as c:
            assert (await c.post(URL, json=body)).status_code == 403
            c.headers.update(AUTH)
            for extra in (dict(prompt="x"), dict(model_dir="/tmp"), dict(pe_python="other"),
                          dict(source=True), dict(source=-1), dict(source="2"), dict(configuration="bad")):
                denied = await c.post(URL, json=dict(body, **extra))
                assert denied.status_code == 422 and not denied.content
            for i in (0, 1, 3):
                assert (await c.post(URL, json=dict(body, source=i))).status_code == 409
            assert not invoked
            meta = (await c.get("/api/studio/source?index=2")).json()
            assert meta["length_preview"] is True
            response = await c.post(URL, json=body)
            assert response.status_code == 200
            assert meta["prompt"] not in response.text and "fixture-" not in response.text
            data = response.json()
            assert data["source"] == 2 and data["configuration"] == alt
            report = data["report"]
            assert report["stage"] == "length_preview" and report["negative"] is None
            assert report["prefixes"][-1]["counts"] == [77, 78]
            assert len(invoked) == 1
            asset = flow.configs.load(pid, keys[0])["reference"]["view"]["asset_id"]
            flow.archive.revoke(pid, asset)
            assert (await c.post(URL, json=body)).status_code == 409
            assert len(invoked) == 1

    asyncio.run(check())
    assert jobs.list(pid) == before


@pytest.mark.parametrize("fault", ["environment", "selected", "other"])
def test_no_results_on_failure_or_concurrent_revocation(tmp_path, monkeypatch, fault):
    flow, pid, keys, _ = setup_project(tmp_path)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], length_paths=PATHS)
    asset = flow.configs.load(pid, keys[int(fault == "other")])["reference"]["view"]["asset_id"]
    invoked = []

    def measure(*args):
        invoked.append(True)
        if fault == "environment":
            raise ValueError("fixture-only environment")
        flow.archive.revoke(pid, asset)
        return fake(*args)

    monkeypatch.setattr(sdxl, "_measure", measure)

    async def check():
        async with client(app) as c:
            c.headers.update(AUTH)
            response = await c.post(URL, json=dict(source=0, configuration=keys[0]))
            assert response.status_code == 409 and not response.content
            assert len(invoked) == 1

    asyncio.run(check())
    assert not Jobs(flow.archive.ws).list(pid)


if __name__ == "__main__":
    from packages.A.R17b.check_browser import serve
    for host in ("RH", "SU"):
        with TemporaryDirectory() as folder, patch.object(sdxl, "_measure", fake):
            flow, pid, keys, alt = setup_project(Path(folder), host)
            try:
                flow.archive.ws.store.migrate(extensions=MIGRATIONS)
                serve([], "lengths_check.mjs", factory=lambda port, token: studio(
                    flow, pid, keys, port, token, allow_version_save=True, length_paths=PATHS,
                    also_configurations=[(keys[0], alt)]))
            finally:
                flow.archive.ws.store.engine.dispose()

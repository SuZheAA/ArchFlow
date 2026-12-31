"""本机分词环境、宿主与档案均为临时测试替身。"""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from packages.A.R02b import sdxl
from packages.A.R16b.projects import ProjectError
from packages.A.R16e.jobs import Jobs
from packages.A.R17b.studio import studio
from packages.A.R17b.test_studio import AUTH, client
from packages.A.R17b.test_studio_templates import setup_project
from packages.A.R17b.test_studio_lengths import PATHS, fake

URL = "/api/studio/sdxl-draft"


def test_only_current_configuration(tmp_path, monkeypatch):
    flow, pid, keys, alt = setup_project(tmp_path)
    args = (flow, pid, keys, 8731, AUTH["X-Preview"])
    with pytest.raises(ProjectError):
        studio(*args, draft_preview=True)
    off = studio(*args, length_paths=PATHS)
    app = studio(*args, length_paths=PATHS, draft_preview=True, also_configurations=[(keys[0], alt)])
    calls = []

    def measure(*args):
        calls.append(True)
        return fake(*args)

    monkeypatch.setattr(sdxl, "_measure", measure)

    async def probe():
        body = dict(source=0, configuration=keys[0], seed=42, strength=.6)
        async with client(off) as c:
            c.headers.update(AUTH)
            assert (await c.post(URL, json=body)).status_code == 404
            assert "draft_preview" not in (await c.get("/api/studio/source?index=0")).json()
        async with client(app) as c:
            assert (await c.post(URL, json=body)).status_code == 403
            c.headers.update(AUTH)
            for params in (dict(seed=True), dict(strength=True), dict(strength=0), dict(steps=101),
                           dict(steps=None), dict(steps=2.5), dict(guidance_scale="5"), dict(guidance_scale=-1),
                           dict(translation={}), dict(approved=True), dict(prompt="x"), dict(pe_python="x"),
                           dict(token_checks=[]), dict(model_dir="x"), dict(source=-1)):
                r = await c.post(URL, json=dict(body, **params))
                assert r.status_code == 422 and not r.content
            for params in (dict(source=1), dict(source=3), dict(configuration=alt), dict(seed=41)):
                assert (await c.post(URL, json=dict(body, **params))).status_code == 409
            r = await c.post(URL, json=dict(body, strength=.01))
            assert r.json()["stage"] == "insufficient_steps" and not calls
            meta = (await c.get("/api/studio/source?index=0")).json()
            assert meta["draft_preview"] is True
            r = await c.post(URL, json=body)
            assert r.status_code == 200 and meta["prompt"] not in r.text and "fixture-" not in r.text
            data = r.json()
            assert data["stage"] == "sdxl_draft" and not data["executable"]
            assert data["counts"] == [77, 77] and data["original_sha256"] == meta["sha256"]
            assert data["options"] == {"strength": .6}
            changed = (await c.post(URL, json=dict(body, steps=20, guidance_scale=0))).json()
            assert changed["draft_sha256"] != data["draft_sha256"]
            assert changed["settings"][3]["value"] == 0 and changed["settings"][1]["source"] == "explicit"
            over = (await c.post(URL, json=dict(body, source=2, configuration=alt))).json()
            assert over["stage"] == "too_long" and "draft_sha256" not in over
            assert len(calls) == 3
            aid = flow.configs.load(pid, keys[0])["reference"]["view"]["asset_id"]
            flow.archive.revoke(pid, aid)
            denied = await c.post(URL, json=body)
            assert denied.status_code == 409 and not denied.content and len(calls) == 3

    asyncio.run(probe())
    assert not Jobs(flow.archive.ws).list(pid)


@pytest.mark.parametrize("fail", ["missing", "revoked", "revoked_over"])
def test_no_result(tmp_path, monkeypatch, fail):
    flow, pid, keys, alt = setup_project(tmp_path)
    app = studio(flow, pid, keys, 8731, AUTH["X-Preview"], length_paths=PATHS, draft_preview=True,
                 also_configurations=[(keys[0], alt)])
    aid = flow.configs.load(pid, keys[0])["reference"]["view"]["asset_id"]

    def measure(*args):
        if fail == "missing":
            raise OSError("fixture")
        flow.archive.revoke(pid, aid)
        return fake(*args)

    monkeypatch.setattr(sdxl, "_measure", measure)

    async def probe():
        async with client(app) as c:
            c.headers.update(AUTH)
            index, key = (2, alt) if fail == "revoked_over" else (0, keys[0])
            r = await c.post(URL, json=dict(source=index, configuration=key, seed=42, strength=.6))
            assert r.status_code == 409 and not r.content

    asyncio.run(probe())
    assert not Jobs(flow.archive.ws).list(pid)


if __name__ == "__main__":
    from packages.A.R17b.check_browser import serve
    from packages.A.R04c import sdxl_canny
    from packages.A.R04c.test_sdxl_canny import control
    from packages.A.R04c.test_sdxl_check import receipt
    from packages.A.R16f import sdxl_inputs
    for host in ("RH", "SU"):
        with (TemporaryDirectory() as folder, patch.object(sdxl, "_measure", fake),
              patch.object(sdxl_inputs, "inspect_inputs", receipt),
              patch.object(sdxl_canny, "inspect_control", control)):
            flow, pid, keys, alt = setup_project(Path(folder), host)
            try:
                serve([], "draft_check.mjs", factory=lambda port, token: studio(
                    flow, pid, keys, port, token, length_paths=PATHS, draft_preview=True, input_preview=True,
                    canny_preview=True,
                    also_configurations=[(keys[0], alt)]))
                assert not Jobs(flow.archive.ws).list(pid)
            finally:
                flow.archive.ws.store.engine.dispose()

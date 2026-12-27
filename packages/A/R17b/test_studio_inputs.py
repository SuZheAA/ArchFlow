"""输入核对接口默认关闭。CI 只用隔离的合成夹具。"""
import asyncio

import pytest

from packages.A.R02b import sdxl
from packages.A.R02b.compiler import InvalidBrief
from packages.A.R04c.test_sdxl_check import receipt
from packages.A.R16b.projects import ProjectError
from packages.A.R16e.jobs import Jobs
from packages.A.R16f import sdxl_inputs
from packages.A.R17b.studio import studio
from packages.A.R17b.test_studio import AUTH, client
from packages.A.R17b.test_studio_draft import URL
from packages.A.R17b.test_studio_lengths import PATHS, fake
from packages.A.R17b.test_studio_templates import setup_project

INPUT = "/api/studio/sdxl-inputs"


def test_only_checked_draft(tmp_path, monkeypatch):
    flow, pid, keys, _ = setup_project(tmp_path)
    args = (flow, pid, keys, 8731, AUTH["X-Preview"])
    with pytest.raises(ProjectError):
        studio(*args, input_preview=True, length_paths=PATHS)
    off = studio(*args, length_paths=PATHS, draft_preview=True)
    app = studio(*args, length_paths=PATHS, draft_preview=True, input_preview=True)
    calls = []

    def inspect(**kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise InvalidBrief({"/inputs": "private"})
        return receipt(**kwargs)

    monkeypatch.setattr(sdxl, "_measure", fake)
    monkeypatch.setattr(sdxl_inputs, "inspect_inputs", inspect)

    async def run():
        async with client(off) as c:
            c.headers.update(AUTH)
            assert (await c.post(INPUT, json={})).status_code == 404
            assert "input_preview" not in (await c.get("/api/studio/source?index=0")).json()
        async with client(app) as c:
            assert (await c.post(INPUT, json={})).status_code == 403
            c.headers.update(AUTH)
            meta = (await c.get("/api/studio/source?index=0")).json()
            assert meta["input_preview"] is True
            params = dict(source=0, configuration=keys[0], seed=42, strength=.6)
            plan = (await c.post(URL, json=params)).json()
            assert (await c.post(INPUT, json=params)).status_code == 422
            body = dict(params, draft_sha256=plan["draft_sha256"])
            for wrong in (dict(draft_sha256="bad"), dict(seed=True), dict(model_dir="other"),
                          dict(pe_python="other"), dict(png="fake"), dict(positive="other")):
                r = await c.post(INPUT, json=dict(body, **wrong))
                assert r.status_code == 422 and not r.content
            for change in (dict(seed=0), dict(source=1), dict(configuration=keys[1]), dict(steps=20),
                           dict(strength=.5), dict(draft_sha256="f"*64)):
                assert (await c.post(INPUT, json=dict(body, **change))).status_code == 409
            assert not calls
            r = await c.post(INPUT, json=body)
            assert r.status_code == 200 and meta["prompt"] not in r.text and "fixture-" not in r.text
            data = r.json()
            assert data["configuration"] == keys[0] and data["source"] == 0
            assert data["record"]["request_sha256"] == plan["request_sha256"]
            assert data["record"]["draft_sha256"] == body["draft_sha256"]
            assert data["record"]["inference"] is False and data["record"]["effective_steps"] == 12
            r = await c.post(INPUT, json=body)
            assert r.status_code == 409 and "private" not in r.text

    asyncio.run(run())
    assert len(calls) == 2 and not Jobs(flow.archive.ws).list(pid)

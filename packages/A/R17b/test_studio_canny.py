"""浏览器只能指定已登记的配置，不能交付任意条件图或本机路径。"""
import asyncio

import pytest

from packages.A.R02b import sdxl
from packages.A.R04c import sdxl_canny as cc
from packages.A.R04c.test_sdxl_canny import control
from packages.A.R04c.test_sdxl_check import receipt
from packages.A.R16b.projects import ProjectError
from packages.A.R16e.jobs import Jobs
from packages.A.R16f import sdxl_inputs
from packages.A.R17b.studio import studio
from packages.A.R17b.test_studio import AUTH, client
from packages.A.R17b.test_studio_draft import URL
from packages.A.R17b.test_studio_inputs import INPUT
from packages.A.R17b.test_studio_lengths import PATHS, fake
from packages.A.R17b.test_studio_templates import setup_project

CHECK = "/api/studio/sdxl-canny"


def test_pair(tmp_path, monkeypatch):
    flow, pid, keys, _ = setup_project(tmp_path)
    args = (flow, pid, keys, 8731, AUTH["X-Preview"])
    with pytest.raises(ProjectError):
        studio(*args, length_paths=PATHS, draft_preview=True, canny_preview=True)
    env = dict(length_paths=PATHS, draft_preview=True, input_preview=True)
    off = studio(*args, **env)
    app = studio(*args, **env, canny_preview=True)
    monkeypatch.setattr(sdxl, "_measure", fake)
    monkeypatch.setattr(sdxl_inputs, "inspect_inputs", receipt)
    calls = []

    def count(**kwargs):
        calls.append(True)
        return control(**kwargs)

    monkeypatch.setattr(cc, "inspect_control", count)

    async def run():
        async with client(off) as c:
            c.headers.update(AUTH)
            assert (await c.post(CHECK, json={})).status_code == 404
            assert "canny_preview" not in (await c.get("/api/studio/source?index=0")).json()
        async with client(app) as c:
            assert (await c.post(CHECK, json={})).status_code == 403
            c.headers.update(AUTH)
            meta = (await c.get("/api/studio/source?index=0")).json()
            assert meta["canny_preview"] is True
            source = dict(source=0, configuration=keys[0])
            params = dict(source, seed=42, strength=.6)
            plan = (await c.post(URL, json=params)).json()
            params.update(draft_sha256=plan["draft_sha256"])
            base = (await c.post(INPUT, json=params)).json()["record"]
            edge = await c.post("/api/studio/edges", json=dict(source, low=100, high=200, mode="overlay"))
            body = dict(params, input_receipt_sha256=base["receipt_sha256"],
                        low=100, high=200, edge_sha256=edge.headers["x-edge-sha256"])
            for bad in (dict(low=False), dict(high=32768), dict(low=1.5), dict(png="private"),
                        dict(model_dir="private"), dict(input_receipt_sha256="")):
                response = await c.post(CHECK, json=dict(body, **bad))
                assert response.status_code == 422 and not response.content
            for wrong in (dict(source=1), dict(configuration=keys[1]), dict(seed=7), dict(steps=20),
                          dict(edge_sha256=edge.headers["x-image-sha256"]), dict(draft_sha256="d"*64),
                          dict(input_receipt_sha256="f"*64), dict(high=100)):
                assert (await c.post(CHECK, json=dict(body, **wrong))).status_code == 409
            assert not calls
            response = await c.post(CHECK, json=body)
            record = response.json()["record"]
            assert record["edge_sha256"] == body["edge_sha256"]
            assert record["input_receipt_sha256"] == base["receipt_sha256"]
            assert record["edge_pixels"] == int(edge.headers["x-edge-pixels"])
            assert not record["inference"] and meta["prompt"] not in response.text

    asyncio.run(run())
    assert len(calls) == 1 and not Jobs(flow.archive.ws).list(pid)

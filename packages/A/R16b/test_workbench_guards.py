import asyncio
from threading import Barrier

import httpx
import pytest

from packages.A.R16b.workbench import create
from packages.A.R16b.projects import Projects, ProjectError
from packages.A.R16e.jobs import Jobs
from packages.A.R16f import adapters
from packages.A.R16g.test_templates import FIELDS


pytestmark = pytest.mark.anyio


def simulation(ws):
    return Jobs(ws, simulated=[adapters.profile(cid) for cid in (adapters.LINE, adapters.BLOCK)])


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def desk(tmp_path):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create(tmp_path)),
                                 base_url="http://127.0.0.1", follow_redirects=True) as client:
        project = (await client.post("/api/projects", json={"name": "项目"})).json()
        root = "/api/projects/" + project["project_id"]
        template = (await client.post(root + "/templates", json={"fields": FIELDS})).json()["brief"]
        body = dict(key="work", capability_id=adapters.LINE, brief_id=template["design_brief_id"],
                    version=1, options={})
        yield client, root, body, project


async def test_http_boundary(desk):
    client, root, body, _ = desk
    assert (await client.get(root, headers={"host": "other.invalid"})).status_code == 400
    assert (await client.post(root + "/jobs", headers={"sec-fetch-site": "cross-site"},
                              json=body)).status_code == 403
    assert (await client.post(root + "/jobs", json=dict(body, version=2**70))).status_code == 422
    assert (await client.get(root + "/templates/x/" + str(2**70) + "/x")).status_code == 422
    assert (await client.get(root + "/work")).json()["jobs"] == []


async def test_retry_requires_original_prompt(desk, monkeypatch):
    client, root, body, _ = desk
    failed = (await client.post(root + "/jobs", json=dict(body, demonstrate_timeout=True))).json()["run"]
    assert failed["attempts"][-1]["error"]["code"] == "TIMEOUT"
    path = root + "/jobs/" + failed["run_id"]
    original = adapters.prepare

    def changed(*args):
        prepared = original(*args)
        prepared["prompt"]["positive"] += "已修改"
        return prepared
    monkeypatch.setattr(adapters, "prepare", changed)
    assert (await client.post(path + "/retry", json={"expected": 1})).json()["detail"] == "VERSION_STALE"
    assert (await client.post(path + "/recover", json={"expected": 1})).status_code == 409
    assert (await client.get(root + "/work")).json()["jobs"][0]["run"] == failed


async def test_recover_before_archive(desk, tmp_path):
    client, root, body, project = desk
    ledger = simulation(Projects(tmp_path).for_owner("local"))
    prior = (await client.post(root + "/jobs", json=body)).json()["run"]
    pending, _ = ledger.submit(project["project_id"], "lost", prior["request"])
    path = root + "/jobs/" + pending["run"]["run_id"] + "/recover"
    archive = {"archive": True, "expected": project["updated_at"]}
    assert (await client.patch(root, json=archive)).status_code == 423
    assert (await client.post(path, json={"expected": 2})).status_code == 409
    run = (await client.post(path, json={"expected": 1})).json()["run"]
    assert run["status"] == "failed"
    error = run["attempts"][-1]["error"]
    assert error["code"] == "INTERRUPTED" and error["retryable"] is True
    assert ledger.read(project["project_id"], run["run_id"])["run"] == run
    assert (await client.post(path, json={"expected": 1})).status_code == 409
    # 上次中断确认迟到，不能把正在运行的第二次尝试结算掉或写入迟到回执。
    pid, rid = project["project_id"], run["run_id"]
    ledger.retry(pid, rid, 1)
    before = ledger.read(pid, rid)
    assert before["run"]["status"] == "running" and len(before["run"]["attempts"]) == 2
    assert (await client.post(path, json={"expected": 1})).status_code == 409
    assert ledger.read(pid, rid) == before
    confirmed = await client.post(path, json={"expected": 2})
    assert confirmed.status_code == 200
    assert confirmed.json()["run"]["attempts"][1]["error"]["code"] == "INTERRUPTED"
    assert (await client.patch(root, json=archive)).status_code == 200


@pytest.mark.parametrize("case", [
    "disk", "type", "invalid_image", "runtime", "attribute", "memory", "wrong_width", "wrong_height"
])
async def test_failure_recorded(desk, case, monkeypatch):
    client, root, body, _ = desk

    simulate = adapters.simulate

    def fail(*args):
        if case == "disk":
            raise OSError("test")
        if case == "type":
            raise TypeError("test")
        if case == "runtime":
            raise RuntimeError("test")
        if case == "memory":
            raise MemoryError("test")
        if case == "attribute":
            raise AttributeError("test")
        if case in ("wrong_width", "wrong_height"):
            request = args[0]
            original = simulate(request)
            from io import BytesIO
            from PIL import Image
            data = BytesIO()
            Image.new("RGB", (640, 3) if case == "wrong_height" else (17, 400)).save(data, "PNG")
            return dict(original, png=data.getvalue())
        return dict(png=b"broken", settings=[])
    with monkeypatch.context() as m:
        if case == "disk":
            m.setattr(Jobs, "_store_output", fail)
        else:
            m.setattr(adapters, "simulate", fail)
        item = (await client.post(root + "/jobs", json=body)).json()
    run = item["run"]
    assert run["status"] == "failed" and item["result"] is None
    code = "STORAGE_FAILED" if case == "disk" else "PROVIDER_REJECTED"
    assert run["attempts"][0]["error"]["code"] == code
    assert not (await client.get(root + "/work")).json()["assets"]
    retried = await client.post(root + "/jobs/" + run["run_id"] + "/retry", json={"expected": 1})
    assert retried.json()["run"]["effective_attempt_no"] == 2


async def test_preset_http(desk, tmp_path):
    client, root, body, _ = desk
    body.pop("key")
    url = root + "/presets"
    response = await client.post(url, json=body)
    key = response.json()["key"]
    assert (await client.post(url, json=body)).json() == {"key": key}
    assert (await client.get(url)).json() == [{"key": key, "label": "住宅 · v1 · line · 宽 640默认 · 种子 0默认"}]
    saved = url + "/" + key
    assert all(v["source"] == "default" for v in (await client.get(saved)).json()["settings"])
    data = dict(body, capability_id=adapters.BLOCK, options={"quality": "high"})
    k2 = (await client.post(url, json=data)).json()["key"]
    assert k2 != key
    labels = {p["key"]: p["label"] for p in (await client.get(url)).json()}
    assert "质量 high" in labels[k2] and "种子" not in labels[k2]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create(tmp_path)),
                                 base_url="http://127.0.0.1", follow_redirects=True) as new:
        q = (await new.get(url + "/" + k2)).json()
        assert {"name": "quality", "value": "high", "source": "explicit"} in q["settings"]
        assert (await new.get(root + "/work")).json()["jobs"] == []
        other = (await new.post("/api/projects", json={"name": "另一项目"})).json()["project_id"]
        assert (await new.get("/api/projects/" + other + "/presets/" + key)).status_code == 409
        path = next(tmp_path.rglob(key + ".json"))
        path.write_bytes(b"{}")
        assert {"key": key, "label": "不可用"} in (await new.get(url)).json()
        assert (await new.get(saved)).json()["detail"] == "DIGEST_MISMATCH"
        assert (await new.get(url + "/" + k2)).json() == q


async def test_preset_limits(desk):
    client, root, body, project = desk
    body.pop("key")
    url = root + "/presets"
    for opt in [{"seed": -1}, {"width": 1025}, {"quality": "high"}, {"width": True}]:
        assert (await client.post(url, json=dict(body, options=opt))).status_code == 422
    assert (await client.post(url, json=dict(body, view_id="fake"))).status_code == 422
    assert (await client.get(url)).json() == []
    key = (await client.post(url, json=body)).json()["key"]
    archive = {"archive": True, "expected": project["updated_at"]}
    assert (await client.patch(root, json=archive)).status_code == 200
    assert (await client.post(url, json=body)).status_code == 409
    assert (await client.get(url + "/" + key)).status_code == 409
    assert (await client.get(url)).status_code == 409


@pytest.mark.parametrize("full", [True, False])
async def test_preset_io_failure(desk, monkeypatch, full):
    import errno
    from packages.A.R17a import configuration

    client, root, body, _ = desk
    body.pop("key")
    url = root + "/presets"
    key = (await client.post(url, json=body)).json()["key"]

    def fail(*args):
        raise OSError(errno.ENOSPC if full else errno.EACCES, "private-path")

    with monkeypatch.context() as m:
        m.setattr(configuration.os, "link", fail)
        r = await client.post(url, json=dict(body, options={"seed": 1}))
    assert r.status_code == (507 if full else 500)
    assert r.json() == {"detail": "PRESET_NO_SPACE" if full else "PRESET_IO_FAILED"}
    assert [p["key"] for p in (await client.get(url)).json()] == [key]
    assert (await client.get(url + "/" + key)).status_code == 200
    assert not (await client.get(root + "/work")).json()["jobs"]


async def test_direct_archive_serializes_with_job_creation(desk, tmp_path):
    client, root, body, project = desk
    ws = Projects(tmp_path).for_owner("local")
    pid = project["project_id"]
    sibling = ws.create("可归档")
    prior = (await client.post(root + "/jobs", json=body)).json()["run"]
    pending, _ = simulation(ws).submit(pid, "pending-direct", prior["request"])
    with pytest.raises(ProjectError, match="PROJECT_HAS_RUNNING_JOB"):
        ws.update(pid, expected=project["updated_at"], archive=True)
    assert ws.open(pid)["updated_at"] == project["updated_at"]
    assert ws.update(sibling["project_id"], expected=sibling["updated_at"],
                     archive=True)["status"] == "archived"
    renamed = ws.update(pid, expected=project["updated_at"], name="处理中")
    recover = root + "/jobs/" + pending["run"]["run_id"] + "/recover"
    assert (await client.post(recover, json={"expected": 1})).status_code == 200
    assert ws.update(pid, expected=renamed["updated_at"], archive=True)["status"] == "archived"


async def test_recover_once_across_two_workbenches(desk, tmp_path, monkeypatch):
    client, root, body, project = desk
    ledger = simulation(Projects(tmp_path).for_owner("local"))
    pid = project["project_id"]
    prior = (await client.post(root + "/jobs", json=body)).json()["run"]
    pending, _ = ledger.submit(pid, "restart", prior["request"])
    rid = pending["run"]["run_id"]
    barrier = Barrier(2, timeout=10)
    receive = Jobs.receive

    def together(self, *args, **kwargs):
        # 两个工作台各有一把进程内锁。在写事务之前同步，复现同时确认。
        barrier.wait()
        return receive(self, *args, **kwargs)

    monkeypatch.setattr(Jobs, "receive", together)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create(tmp_path)),
                                 base_url="http://127.0.0.1", follow_redirects=True) as peer:
        path = root + "/jobs/" + rid + "/recover"
        results = await asyncio.gather(client.post(path, json={"expected": 1}),
                                       peer.post(path, json={"expected": 1}))
    replies = sorted(results, key=lambda response: response.status_code)
    assert [r.status_code for r in replies] == [200, 409]
    assert replies[1].json()["detail"] == "STATE_INCONSISTENT"
    saved = ledger.read(pid, rid)
    assert saved == replies[0].json()
    attempt = saved["run"]["attempts"][-1]
    assert attempt["error"]["code"] == "INTERRUPTED"
    assert attempt["late_receipt_ids"] == []


@pytest.mark.parametrize("adapter", ["LINE", "BLOCK"])
async def test_prior_id_interruption_only(desk, tmp_path, monkeypatch, adapter):
    client, root, body, project = desk
    pid = project["project_id"]
    ledger = simulation(Projects(tmp_path).for_owner("local"))
    body = dict(body, capability_id=getattr(adapters, adapter))
    prior = (await client.post(root + "/jobs", json=body)).json()["run"]
    pending, _ = ledger.submit(pid, "prior", prior["request"])
    rid = pending["run"]["run_id"]
    path = root + "/jobs/" + rid
    monkeypatch.setattr(adapters, adapter, "cap_replaced02")
    monkeypatch.setattr(adapters, "simulate", lambda *_: pytest.fail("不得重跑"))
    with monkeypatch.context() as patch:
        original = adapters.profile

        def incompatible(cid):
            return dict(original(cid), model=dict(model_id="simulation-other", revision=None))

        patch.setattr(adapters, "profile", incompatible)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create(tmp_path)),
                                     base_url="http://127.0.0.1") as wrong:
            response = await wrong.post(path + "/recover", json={"expected": 1})
            assert response.status_code == 409 and response.json()["detail"] == "FIELD_UNSUPPORTED"
            assert ledger.read(pid, rid) == pending
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create(tmp_path)),
                                 base_url="http://127.0.0.1") as peer:
        assert (await peer.post(path + "/recover", json={"expected": 2})).status_code == 409
        assert ledger.read(pid, rid) == pending
        response = await peer.post(path + "/recover", json={"expected": 1})
        assert response.status_code == 200
        item = ledger.read(pid, rid)
        assert item == response.json() and item["run"]["status"] == "failed"
        assert item["result"] is None and item["output"] is None
        assert item["run"]["request"] == prior["request"]
        error = item["run"]["attempts"][0]["error"]
        assert error["code"] == "INTERRUPTED" and not error["retryable"]
        for op in ("recover", "retry"):
            assert (await peer.post(path + "/" + op, json={"expected": 1})).status_code in (409, 422)
        assert ledger.read(pid, rid) == item
        r = await peer.patch(root, json=dict(archive=True, expected=project["updated_at"]))
        assert r.status_code == 200

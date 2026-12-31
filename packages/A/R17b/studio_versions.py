"""校样页可选的版本写入口。仅保存当前成功回执。可在启动时点名历史父版。"""
from hashlib import sha256
from io import BytesIO
from typing import Literal

from fastapi import Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field

from packages.A.R08a.history import History
from packages.A.R16b.projects import ProjectError
from packages.A.R17c.reopen import Version, _assets
from .studio_templates import confirm_assets


OPERATION = "^[0-9a-f]{32}$"


class Receipt(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    operation: str = Field(pattern=OPERATION)


class Save(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    slot: int = Field(ge=0)
    configuration: str = Field(pattern="^[0-9a-f]{64}$")
    run: str = Field(pattern="^run_[0-9a-f]{24}$")
    attempt: int = Field(ge=1)
    parent: str | None = Field(pattern="^[0-9a-f]{64}$")
    decision: Literal["keep", "reject", "revise"]
    reason: str = Field(min_length=1, max_length=1000)
    comment: str = Field(min_length=1, max_length=1000)
    confirmed: bool
    operation: str | None = Field(default=None, pattern=OPERATION)


def _verify_parent(flow, pid, source, version, assets=None, *, bundle=None, configs=None):
    # 重开校验整包与来源授权。父链每一版只允许种子与选定配置不同。
    base = flow.configs.load(pid, source)
    if bundle is None:
        bundle = Version(flow, pid, version).restore()
    for node in bundle["chain"]:
        cfg = flow.configs.load(pid, node["candidate"]["configuration"])
        if configs is not None:
            configs.add(node["candidate"]["configuration"])
        req = cfg["request"]
        if assets is not None:
            ref = node["candidate"]
            assets.update((ref["original_id"], req["input_asset_id"], ref["asset_id"]))
        settings = req["settings"]
        if (len(settings) != 1 or settings[0]["name"] != "seed" or settings[0]["source"] != "explicit"
                or dict(cfg, request=dict(req, settings=base["request"]["settings"])) != base):
            raise ProjectError("SOURCE_MISMATCH")
    return dict(version=version, seed=bundle["request"]["settings"][0]["value"])


def install(app, flow, pid, panels, serial, sources, resume_parents, *, check_fields):
    history = History(flow)
    with history.ws.store.engine.connect() as db:
        if not db.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='iterations'").first():
            raise ProjectError("VERSION_TABLE_MISSING")

    candidates = {}
    saved = {}
    receipts = {}
    located = {}
    prior = {}
    for source, version in resume_parents:
        if source not in sources or version in prior:
            raise ProjectError("SOURCE_MISMATCH")
        _verify_parent(flow, pid, source, version)
        prior[version] = source

    def choices(source, assets):
        configs = {source}
        rows = [_verify_parent(flow, pid, source, version, assets, configs=configs)
                for version, key in prior.items() if key == source]
        if rows:
            # 独立配置文件变化不会改变数据库版本。素材授权仍由外层在返回前复核。
            for key in sorted(configs):
                flow.configs._stored(pid, key)
        return rows

    def register(slot, attempt, source):
        # 只有重新提交看到成功回执后才能保存。重试页不直接授予保存权限。
        candidates[slot] = (attempt, source)

    def response(version, source, operation, reply=None, *, lookup=False):
        view = Version(flow, pid, version)
        if reply is None:
            view.restore()
        else:
            # 查回执时沿用版本回看的整链素材集合，防止只核对当前原图。
            with history.ws.store.engine.connect() as db:
                stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
                bundle = view.restore()
                assets = _assets(flow, pid, bundle)
                if lookup:
                    _verify_parent(flow, pid, source, version, assets, bundle=bundle)
                status = history.ws.open(pid)["status"]
                if lookup and status != "active":
                    raise ProjectError("PROJECT_ARCHIVED")
                configs = {node["candidate"]["configuration"] for node in bundle["chain"]}
                configs.add(source)
                expiry = confirm_assets(flow, pid, db, stamp, assets, configs=configs)
                reply.headers["X-Receipt-Expires-Ms"] = "none" if expiry is None else str(expiry)
                reply.headers["X-Receipt-Project"] = status
        # 查询只产生只读回看入口，不能把查到的版本变成可选父版。
        registry = located if lookup else saved
        if version not in registry:
            registry[version] = (len(panels), source)
            panels.append(view)
        slot, _ = registry[version]
        result = dict(slot=slot, version=version, project=pid, simulated=True)
        if operation is not None:
            result["operation"] = operation
        return result

    def reread(operation, reply=None):
        # 仅在当前校样服务内定位，不枚举项目历史。返回前复核原图与父链授权。
        if operation not in receipts:
            raise ProjectError("REF_MISSING")
        _, version, source = receipts[operation]
        return response(version, source, operation, reply)

    @app.post("/api/studio/save-receipt", dependencies=[Depends(check_fields)])
    def receipt(body: Receipt, reply: Response):
        with serial:
            return reread(body.operation, reply)

    @app.post("/api/studio/save", dependencies=[Depends(check_fields)])
    def save(body: Save):
        with serial:
            if not body.confirmed or body.slot not in candidates:
                raise ProjectError("REF_MISSING")
            operation = body.operation
            if operation is not None:
                fingerprint = sha256(body.model_dump_json().encode("utf8")).digest()
                if operation in receipts:
                    if receipts[operation][0] != fingerprint:
                        raise ProjectError("SOURCE_MISMATCH")
                    return reread(operation)
            attempt, source = candidates[body.slot]
            panel = panels[body.slot]
            if (body.run != panel.rid or body.configuration != panel.key
                    or body.attempt != attempt or panel.read()["effective"] != attempt):
                raise ProjectError("SOURCE_MISMATCH")
            if body.parent is not None:
                if prior.get(body.parent) == source:
                    _verify_parent(flow, pid, source, body.parent)
                elif body.parent in saved and saved[body.parent][1] == source:
                    panels[saved[body.parent][0]].restore()
                else:
                    raise ProjectError("SOURCE_MISMATCH")
            version = history.save(pid, panel.key, panel.rid, parent=body.parent,
                                   reason=body.reason, comment=body.comment, decision=body.decision)
            # 写入已返回。即使紧接着的读回失败，也可在本次进程内重新核验。
            if operation is not None:
                receipts[operation] = (fingerprint, version, source)
            return response(version, source, operation)

    # 旧版 R08a 没有精确定位能力，保持原先的保存和查回执功能。
    available = callable(getattr(history, "locate", None))
    if available:
        from packages.A.R08a.locate import _request

        async def original_decision(request: Request):
            # 沿用 R08a 的严格解析，包括重复字段、显式父版和尝试号类型。
            if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
                raise RequestValidationError([])
            raw = bytearray()
            async for block in request.stream():
                if len(raw) + len(block) > 65536:
                    raise RequestValidationError([])
                raw.extend(block)
            try:
                return _request(BytesIO(raw))
            except (ValueError, RecursionError, ProjectError):
                raise RequestValidationError([]) from None

        @app.post("/api/studio/locate/{index}")
        def locate(index: int, reply: Response, fields=Depends(original_decision)):
            project, key, rid, decision = fields
            with serial:
                if project != pid or not 0 <= index < len(sources):
                    raise ProjectError("SOURCE_MISMATCH")
                source = sources[index]
                parent = decision["parent"]
                # 接续入口可能直接点名已存子版。仅命中该子版本身时允许回看，
                # 不能把它的父版当作已获准的起点，也不能查同父的其他子版。
                known = (parent is None or prior.get(parent) == source
                         or (parent in saved and saved[parent][1] == source))
                if not known and source not in prior.values():
                    raise ProjectError("SOURCE_MISMATCH")
                version = history.locate(pid, key, rid, **decision)
                if not known and prior.get(version) != source:
                    raise ProjectError("SOURCE_MISMATCH")
                return response(version, source, None, reply, lookup=True)

    return register, choices, available

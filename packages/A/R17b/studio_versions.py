"""校样页可选的版本写入口。服务只认当前会话中已核对成功的任务。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from packages.A.R08a.history import History
from packages.A.R16b.projects import ProjectError
from packages.A.R17c.reopen import Version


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


def install(app, flow, pid, panels, serial):
    history = History(flow)
    with history.ws.store.engine.connect() as db:
        if not db.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='iterations'").first():
            raise ProjectError("VERSION_TABLE_MISSING")

    candidates = {}
    saved = {}

    def register(slot, attempt, source):
        # 只有重新提交看到成功回执后才能保存。重试页不直接授予保存权限。
        candidates[slot] = (attempt, source)

    @app.post("/api/studio/save")
    def save(body: Save):
        with serial:
            if not body.confirmed or body.slot not in candidates:
                raise ProjectError("REF_MISSING")
            attempt, source = candidates[body.slot]
            panel = panels[body.slot]
            if (body.run != panel.rid or body.configuration != panel.key
                    or body.attempt != attempt or panel.read()["effective"] != attempt):
                raise ProjectError("SOURCE_MISMATCH")
            if body.parent is not None:
                if body.parent not in saved or saved[body.parent][1] != source:
                    raise ProjectError("SOURCE_MISMATCH")
                panels[saved[body.parent][0]].restore()
            version = history.save(pid, panel.key, panel.rid, parent=body.parent,
                                   reason=body.reason, comment=body.comment, decision=body.decision)
            # 即使上次提交已写入，也要重新核对授权和整条父链再给出预览。
            view = Version(flow, pid, version)
            view.restore()
            if version not in saved:
                saved[version] = (len(panels), source)
                panels.append(view)
            return dict(slot=saved[version][0], version=version, project=pid, simulated=True)

    return register

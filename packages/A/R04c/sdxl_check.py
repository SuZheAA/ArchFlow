"""把本机 SDXL 草案与已登记的归一图、真实 CPU 输入核对绑定。"""
from copy import deepcopy
from hashlib import sha256
import re

from packages.A.R02b.compiler import InvalidBrief, digest, guarded
from packages.A.R16b.projects import ProjectError
from packages.A.R16f import sdxl_inputs
from .sdxl_draft import prepare


@guarded
def verify(flow, pid, key, options, expected_draft_sha256, *, pe_python, model_dir):
    """只接受后台预置环境。无翻译、无负向、无控制，不写任务和结果。"""
    if type(expected_draft_sha256) is not str or not re.fullmatch("[0-9a-f]{64}", expected_draft_sha256):
        raise ProjectError("VERSION_STALE")
    env = dict(pe_python=pe_python, model_dir=model_dir)
    options = deepcopy(options)
    with flow.archive.ws.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()

        def replay():
            item = prepare(flow, pid, key, options, **env)
            if item["draft_sha256"] != expected_draft_sha256:
                raise ProjectError("VERSION_STALE")
            return item

        draft = replay()
        req = draft["request"]
        prompt = req["prompt"]
        if (prompt["negative"] is not None or prompt["language"] != "zh" or req["controls"]
                or req["parent_result_id"] is not None):
            raise InvalidBrief({"/request": "FIELD_UNSUPPORTED"})
        aid = req["input_asset_id"]
        row, png = flow.archive.read(pid, aid)
        source = draft["normalized_sha256"]
        if (row["role"] != "normalized" or row["asset_id"] != aid or row["sha256"] != source
                or sha256(png).hexdigest() != source):
            raise ProjectError("SOURCE_MISMATCH")
        result = sdxl_inputs.inspect_inputs(png=png, normalized_sha256=source,
                                            positive=prompt["positive"], settings=req["settings"], **env)
        # 丢弃正文、路径及任何意外附加项。回执不具备执行或持久化语义。
        if (result["stage"] != "cpu_input_check" or result["executable"] is not False
                or result["inference"] is not False or result["normalized_sha256"] != source
                or result["seed"] != req["settings"][0]["value"]
                or result["requested_steps"] != req["settings"][1]["value"]
                or not re.fullmatch("[0-9a-f]{64}", result["tensor_sha256"])):
            raise ProjectError("SOURCE_MISMATCH")
        record = dict(stage="sdxl_inputs_verified", executable=False, inference=False,
                      draft_sha256=expected_draft_sha256, request_sha256=draft["request_sha256"],
                      original_sha256=draft["original_sha256"], normalized_sha256=source,
                      tensor_sha256=result["tensor_sha256"], preprocessing_sha256=digest(result),
                      requested_steps=result["requested_steps"], effective_steps=result["effective_steps"],
                      classifier_free_guidance=result["classifier_free_guidance"], seed=result["seed"])
        if (replay() != draft or flow.archive.read(pid, aid) != (row, png)
                or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
            raise ProjectError("VERSION_STALE")
        return dict(record, receipt_sha256=digest(record))

"""把本机 SDXL 草案与已登记的归一图、真实 CPU 输入核对绑定。"""
from copy import deepcopy
from hashlib import sha256
import re

from packages.A.R02b.compiler import InvalidBrief, digest, guarded
from packages.A.R16f import worker_guard
from packages.A.R16b.projects import ProjectError
from packages.A.R16f import sdxl_inputs
from .sdxl_draft import prepare


def _same_receipt(value, expected):
    """固定回执的字段和类型均须相同。布尔值、整数和浮点数不得相互代替。"""
    if type(value) is not type(expected):
        return False
    if type(expected) is dict:
        return (value.keys() == expected.keys()
                and all(_same_receipt(value[k], v) for k, v in expected.items()))
    if type(expected) is list:
        return (len(value) == len(expected)
                and all(_same_receipt(x, y) for x, y in zip(value, expected)))
    return value == expected


def _tensor_digest(png, *, batches=None):
    """按当前图像独立查表并逐平面计算，不保留整批浮点副本。"""
    import numpy as np

    image = sdxl_inputs._image(png, mode="RGB" if batches is None else "L")
    table = np.arange(256, dtype=np.float32) / 255
    result = sha256()
    if batches is None:
        table = (table * 2 - 1).astype("<f4")
        for layer in image.split():
            result.update(table[np.asarray(layer)])
    else:
        plane = table.astype("<f2")[np.asarray(image)]
        for _ in range(3 * batches):
            result.update(plane)
    return result.hexdigest()


def _current_source(flow, pid, key, db, stamp, expected):
    # 取得执行锁后按配置键重新核查项目、视图、两份素材与授权，不在锁内重跑分词。
    ref = flow.configs.load(pid, key)["reference"]
    if (not ref or ref["original_sha256"] != expected["original_sha256"]
            or ref["normalized_sha256"] != expected["normalized_sha256"]
            or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
        raise ProjectError("VERSION_STALE")


def _image_expectation(draft, png):
    req = draft["request"]
    source = draft["normalized_sha256"]
    # 固定本次调用前的已核准参数，避免把同图、同种子、不同强度的回执绑定到当前草案。
    values = {field["name"]: field["value"] for field in req["settings"]}
    effective = int(values["steps"] * values["strength"])
    guidance = values["guidance_scale"] > 1
    # 本草案固定使用 Euler leading、1000 个训练步和偏移 1。
    steps = values["steps"]
    expected = dict(stage="cpu_input_check", executable=False, inference=False,
                    scheduler="EulerDiscreteScheduler", versions=dict(sdxl_inputs._VERSIONS),
                    configs=dict(sdxl_inputs._FILES), seed=values["seed"], normalized_sha256=source,
                    requested_steps=steps, effective_steps=effective, classifier_free_guidance=guidance,
                    timesteps=[float(i * (1000 // steps) + 1) for i in reversed(range(effective))],
                    tensor_sha256=_tensor_digest(png))
    record = dict(stage="sdxl_inputs_verified", executable=False, inference=False,
                  draft_sha256=draft["draft_sha256"], request_sha256=draft["request_sha256"],
                  original_sha256=draft["original_sha256"], normalized_sha256=source,
                  tensor_sha256=expected["tensor_sha256"], preprocessing_sha256=digest(expected),
                  requested_steps=steps, effective_steps=effective,
                  classifier_free_guidance=guidance, seed=values["seed"])
    return expected, dict(record, receipt_sha256=digest(record))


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
            worker_guard.ensure_active()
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
        expected, record = _image_expectation(draft, png)

        def recheck():
            _current_source(flow, pid, key, db, stamp, draft)

        with worker_guard.recheck_before_start(recheck):
            result = sdxl_inputs.inspect_inputs(png=png, normalized_sha256=source,
                                                positive=prompt["positive"], settings=req["settings"], **env)
        if not _same_receipt(result, expected):
            raise ProjectError("SOURCE_MISMATCH")
        if (replay() != draft or flow.archive.read(pid, aid) != (row, png)
                or db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp):
            raise ProjectError("VERSION_STALE")
        worker_guard.ensure_available()
        return record

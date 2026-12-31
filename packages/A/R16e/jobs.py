"""单机模拟执行账本。回执只允许受信执行器提交。"""
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from secrets import token_hex

from packages.A.R16c.archive import read_scope
from packages.A.R02b.compiler import digest, validate
from packages.A.R16b.projects import ProjectError, timestamp

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def uid(prefix):
    return prefix + "_" + token_hex(12)


def failure(code="TIMEOUT", message="本机演示超时"):
    return dict(code=code, message=message, field=None, stage="inference", retryable=True)


def start(run):
    attempt = dict(attempt_id=uid("att"), attempt_no=len(run["attempts"]) + 1,
                   status="running", started_at=timestamp(), ended_at=None,
                   receipt_id=None, late_receipt_ids=[], environment_ref="local-simulation-v1",
                   effective_settings=[], peak_vram_mib=None, error=None,
                   timing_ms=dict.fromkeys("queue load preprocess inference decode store".split()),
                   cost=dict(currency="USD", amount="0"))
    run["attempts"].append(attempt)
    run["status"] = "running"
    validate(run, "run")


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("重复键")
    return result


def _record(row):
    """回执和重试只能更新查询命中的行，不能用错位的正文重定向写入。"""
    pid, rid, key, raw = row
    try:
        if type(raw) is not str:
            raise ValueError
        item = json.loads(raw, object_pairs_hook=_unique_keys)
        run = item["run"]
        if (run["project_id"], run["run_id"], run["idempotency_key"]) != (pid, rid, key):
            raise ProjectError("STATE_INCONSISTENT")
        attempts = run["attempts"]
        if not isinstance(attempts, list) or not attempts:
            raise ProjectError("STATE_INCONSISTENT")
        seen = set()
        for number, att in enumerate(attempts, 1):
            aid = att["attempt_id"]
            if (type(att["attempt_no"]) is not int or att["attempt_no"] != number
                    or not isinstance(aid, str) or not aid.strip() or aid in seen):
                raise ProjectError("STATE_INCONSISTENT")
            seen.add(aid)
        if digest(run["request"]) != run["request_sha256"]:
            raise ProjectError("DIGEST_MISMATCH")
    except (KeyError, ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ProjectError("STATE_INCONSISTENT") from exc
    return item


def _check_receipts(run):
    owners = {}
    for number, attempt in enumerate(run["attempts"], 1):
        receipt = attempt["receipt_id"]
        late = attempt["late_receipt_ids"]
        state = attempt["status"]
        if (number < len(run["attempts"]) and state != "failed"
                or state not in ("running", "succeeded", "failed")
                or (state == "running") != (receipt is None)
                or (state == "running" and late)):
            return "ATTEMPT_STATE"
        if len(set(late)) != len(late):
            return "DUPLICATE_RECEIPT"
        # 同一回执允许作为本次尝试的迟到事件出现一次，不能跨尝试认领。
        for value in late + ([] if receipt is None else [receipt]):
            if not value.strip() or owners.setdefault(value, number) != number:
                return "DUPLICATE_RECEIPT"
    if run["status"] != run["attempts"][-1]["status"]:
        return "ATTEMPT_STATE"
    return None


def _check_output_links(item):
    run, result, output = item["run"], item["result"], item["output"]
    n = run["effective_attempt_no"]
    if run["status"] != "succeeded":
        if n is not None or result is not None or output is not None:
            return "RESULT_MISMATCH"
        return None
    validate(result, "result")
    validate(output, "asset")
    # 模式与字典相等比较都可接受等值小数。先复核任务中保存的输出副本。
    size = output["pixel_size"]
    if (any(type(value) is not int for value in (output["byte_length"], size["width"], size["height"]))
            or (output["exif_orientation"] is not None and type(output["exif_orientation"]) is not int)):
        return "RESULT_MISMATCH"
    if (type(n) is not int or n != len(run["attempts"])
            or type(result["attempt_no"]) is not int or result["attempt_no"] != n
            or result["status"] != "valid" or result["simulated"] is not True
            or result["run_id"] != run["run_id"] or result["project_id"] != run["project_id"]
            or output["project_id"] != run["project_id"] or output["role"] != "output"
            or result["asset_id"] != output["asset_id"]
            or type(output["origin"].get("attempt_no")) is not int
            or output["origin"] != dict(type="run_output", run_id=run["run_id"], attempt_no=n)):
        return "RESULT_MISMATCH"
    return None


def _claim(db, run):
    # BEGIN IMMEDIATE 内检查新尝试，跨项目仅查询是否已占用，不返回其他记录。
    start(run)
    aid = run["attempts"][-1]["attempt_id"]
    if db.exec_driver_sql(
            "SELECT 1 FROM runs AS r, "
            "json_each(CASE WHEN json_valid(r.record) THEN r.record END, '$.run.attempts') AS a "
            "WHERE CASE WHEN a.type='object' THEN json_extract(a.value,'$.attempt_id') END=? "
            "LIMIT 1", (aid,)).first():
        raise ProjectError("STATE_INCONSISTENT")


class Jobs:
    def __init__(self, workspace, *, simulated=()):
        self.ws = workspace
        # 能力只能由受信执行器在构造时提供。未绑定时仍可查历史。
        self._tasks = {}
        for cap in deepcopy(tuple(simulated)):
            validate(cap, "capability")
            cid = cap["capability_id"]
            if (cid in self._tasks or cap["mode"] != "simulated" or cap["provider"] != "local"
                    or cap["billing"] != "free" or cap["data_egress"] != "none"):
                raise ProjectError("FIELD_UNSUPPORTED")
            self._tasks[cid] = frozenset(cap["tasks"])

    def _check(self, request):
        if (not isinstance(request, dict) or type(request.get("capability_id")) is not str
                or type(request.get("task")) is not str
                or request["task"] not in self._tasks.get(request["capability_id"], ())):
            raise ProjectError("FIELD_UNSUPPORTED")

    def _writable(self, item):
        self._check_state(item, writing=True)

    def _check_state(self, item, *, writing):
        run = item["run"]
        if item.get("mode") != "simulated":
            raise ProjectError("STATE_INCONSISTENT")
        # 列表已由 _record 核过摘要，历史任务不依赖当前执行器。
        if writing:
            if digest(run["request"]) != run["request_sha256"]:
                raise ProjectError("STATE_INCONSISTENT")
            self._check(run["request"])
        try:
            validate(run, "run")
            if not (_check_receipts(run) or _check_output_links(item)):
                return
        except (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError, RecursionError):
            pass
        raise ProjectError("STATE_INCONSISTENT")

    @contextmanager
    def transaction(self, pid):
        self.ws.scope(pid, "tasks")
        with self.ws.store.engine.begin() as db:
            db.exec_driver_sql("BEGIN IMMEDIATE")
            self.ws.scope(pid, "tasks")
            try:
                yield db
            except Exception:
                pending = db.info.pop("uncommitted_file", None)
                if pending:
                    pending.unlink(missing_ok=True)
                raise

    def list(self, pid):
        read_scope(self.ws, pid, "tasks")
        with self.ws.store.engine.connect() as db:
            items = [_record(row) for row in db.exec_driver_sql(
                "SELECT project_id,run_id,idem,record FROM runs WHERE project_id=? "
                "ORDER BY rowid DESC", (pid,))]
        # 归档也依赖这份列表。不能用与最后一次尝试矛盾的状态放行归档。
        for item in items:
            self._check_state(item, writing=False)
        return items

    def submit(self, pid, key, request):
        request = deepcopy(request)
        fingerprint = digest(request)
        with self.transaction(pid) as db:
            row = db.exec_driver_sql(
                "SELECT project_id,run_id,idem,record FROM runs WHERE project_id=? AND idem=?",
                (pid, key)).first()
            if row is not None:
                existing = _record(row)
                if existing["run"]["request_sha256"] != fingerprint:
                    raise ProjectError("IDEMPOTENCY_CONFLICT")
                self._writable(existing)
                return existing, False
            self._check(request)
            run = dict(contract="run", contract_version="1.0", run_id=uid("run"),
                       project_id=pid, idempotency_key=key, request=request,
                       request_sha256=fingerprint, budget=None, attempts=[],
                       effective_attempt_no=None, created_at=timestamp())
            _claim(db, run)
            record = dict(run=run, result=None, output=None, mode="simulated")
            db.exec_driver_sql("INSERT INTO runs(project_id,run_id,idem,record) VALUES(?,?,?,?)",
                               (pid, run["run_id"], key, json.dumps(record)))
            return record, True

    def _get(self, db, pid, rid):
        row = db.exec_driver_sql(
            "SELECT project_id,run_id,idem,record FROM runs WHERE project_id=? AND run_id=?",
            (pid, rid)).first()
        if row is None:
            raise ProjectError("REF_MISSING")
        return _record(row)

    def read(self, pid, rid):
        read_scope(self.ws, pid, "tasks")
        with self.ws.store.engine.connect() as db:
            return self._get(db, pid, rid)

    def _save(self, db, item):
        run = item["run"]
        validate(run, "run")
        db.exec_driver_sql("UPDATE runs SET record=? WHERE project_id=? AND run_id=?",
                           (json.dumps(item), run["project_id"], run["run_id"]))
        return item

    def retry(self, pid, rid, expected):
        with self.transaction(pid) as db:
            item = self._get(db, pid, rid)
            self._writable(item)
            run = item["run"]
            if type(expected) is not int:
                raise ProjectError("PARAMETER_INVALID")
            if (run["status"] != "failed" or len(run["attempts"]) != expected
                    or not run["attempts"][-1]["error"]["retryable"]):
                raise ProjectError("STATE_INCONSISTENT")
            _claim(db, run)
            return self._save(db, item)

    def receive(self, pid, rid, number, receipt, *, error=None, png=None, settings=()):
        with self.transaction(pid) as db:
            item = self._get(db, pid, rid)
            self._writable(item)
            run = item["run"]
            attempts = run["attempts"]
            if type(number) is not int or not isinstance(receipt, str) or not receipt.strip():
                raise ProjectError("PARAMETER_INVALID")
            if not 1 <= number <= len(attempts):
                raise ProjectError("REF_MISSING")
            att = attempts[number - 1]
            if any(a is not att and receipt in [a["receipt_id"], *a["late_receipt_ids"]]
                   for a in attempts):
                raise ProjectError("DUPLICATE_RECEIPT")
            if number != len(attempts) or att["status"] != "running":
                if receipt not in att["late_receipt_ids"]:
                    att["late_receipt_ids"].append(receipt)
                return self._save(db, item)
            if (error is None) == (png is None):
                raise ProjectError("STATE_INCONSISTENT")
            state = "failed" if error is not None else "succeeded"
            att.update(status=state, ended_at=timestamp(), receipt_id=receipt, error=error,
                       effective_settings=list(settings))
            run["status"] = state
            if error is not None:
                return self._save(db, item)
            run["effective_attempt_no"] = number
            item["output"], item["result"] = self._store_output(db, run, png)
            return self._save(db, item)

    def _store_output(self, db, run, png):
        from packages.A.R16c.archive import inspect_image
        pid, rid, n = run["project_id"], run["run_id"], run["effective_attempt_no"]
        media, size, orientation = inspect_image(png, 24000000)
        if media != "image/png":
            raise ProjectError("FORMAT_UNSUPPORTED")
        aid, now = uid("ast"), timestamp()
        output = dict(contract="asset", contract_version="1.0", project_id=pid, asset_id=aid,
                      role="output", media_type=media, filename="simulation.png",
                      sha256=sha256(png).hexdigest(), byte_length=len(png), pixel_size=size,
                      exif_orientation=orientation, created_at=now,
                      origin=dict(type="run_output", run_id=rid, attempt_no=n),
                      rights=dict(local_use="allowed", external_processing="denied",
                                  authorization_ref="local-synthetic", expires_at=None, revoked_at=None))
        result = dict(contract="result", contract_version="1.0", project_id=pid,
                      result_id=uid("res"), run_id=rid, attempt_no=n, asset_id=aid,
                      simulated=True, status="valid", quarantine_reason=None, created_at=now)
        validate(output, "asset")
        validate(result, "result")
        path = self.ws.scope(pid, "files") / aid
        with path.open("xb") as file:
            db.info["uncommitted_file"] = path
            file.write(png)
            file.flush()
            os.fsync(file.fileno())
        db.exec_driver_sql("INSERT INTO assets(project_id,asset_id,record) VALUES(?,?,?)",
                           (pid, aid, json.dumps(output)))
        return output, result

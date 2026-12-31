"""PM 峰值与耗时基线：空载采样、分阶段计量、可复算记录。

idle      核对前置条件，再用 nvidia-smi 采集空载基线。不加载模型
rehearse  用虚构的设备走完整个流程，不接触 GPU
verify    只凭记录复算汇总、检查项和结论

本版没有真实推理入口。两种记录都不能作为 PM 通过的证据。只用标准库，不联网。
"""
from __future__ import annotations

import argparse
import csv
import json
import queue
import re
import statistics
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from packages.B.PE import env_fingerprint as pe  # noqa: E402
from packages.B.PM.worker import KINDS, MARK, REUSABLE, RUNS, STAGES, STEPS  # noqa: E402
from packages.B.PW import check_weights as pw  # noqa: E402

RECORD_VERSION = "pm-record 0.1"
SOURCES = ("packages/B/PM/baseline.py", "packages/B/PM/worker.py", "packages/B/EXP/worker.py",
           "packages/B/PW/check_weights.py", "packages/B/PE/env_fingerprint.py")
RESERVATIONS = ROOT / "docs/management/Sprint-Reservations.csv"
PLANS = {"idle": {"idle_count": 30, "interval_ms": 1000}, "rehearsal": {"idle_count": 5, "interval_ms": 100}}
GPU = pe.PROFILES["windows-gpu"]
DEVICE, OPERATOR = GPU["gpu_name"], "A"  # 预约表“设备”“操作人”两列的约定写法
MIN_FREE_MIB = 3103  # PX 第二节推算的去噪权重驻留量，不含激活值。低于它一定不够，高于它也不保证够
MAX_GAP_MS = 3000  # 初始设定，待本机数据校准
ROUNDING_MIB = 2  # nvidia-smi 各项分别取整，已用加空闲可能比总量多出的误差
READ_TIMEOUT_S = 30
MARGIN_S = 1  # created_at 只到秒，预约覆盖按多算一秒核对
SPILL_STEP_RATIO, SPILL_USED_PCT, SPILL_SAMPLES = 3, 98, 3  # 前两项取自 PX 第二节，“持续”按连续 3 次采样计
STARTUP_S, HEARTBEAT_S = 60, 60
READINGS = ("used_mib", "free_mib", "total_mib", "utilization_pct")
FIELDS = ("record_version", "kind", "synthetic", "created_at", "env_ref", "pw_sha256", "sources", "conclusion", "checks",
          "summary", "facts")
UTC = "%Y-%m-%dT%H:%M:%SZ"


# ---------- 前置条件 ----------

def slot(rows: list[dict], now: datetime, seconds: int, env_ref: str) -> dict:
    """返回覆盖本次采样的 PM 独占预约。表头见 Sprint-Reservations.csv。"""
    end, active = now + timedelta(seconds=seconds), []
    for row in rows:
        if row["状态"] != "已预约":
            continue
        times = [datetime.fromisoformat(row[name]) for name in ("开始时间含时区", "结束时间含时区")]
        if any(item.tzinfo is None for item in times) or times[0] >= times[1]:
            raise ValueError("预约时间须含时区，且结束晚于开始")
        if times[0] < end and now < times[1]:
            active.append((row, *times))
    if len(active) != 1:
        raise ValueError("当前时段没有预约" if not active else "当前时段有重叠预约")
    row, start, stop = active[0]
    if row["工作包"] != "PM" or row["独占"] != "是" or start > now or stop < end:
        raise ValueError("当前预约不是 PM 独占，或没有覆盖整个采样时段")
    if row["设备"] != DEVICE or row["操作人"] != OPERATOR:
        raise ValueError(f"预约的设备须为 {DEVICE}，操作人须为 {OPERATOR}")
    if row["环境摘要"] not in ("", env_ref):
        raise ValueError("预约的环境摘要与 PE 回执的 env_ref 不同")
    # 开始向后取整到秒，结束向前取整，记录里的时段不会比预约更宽
    start = start.astimezone(timezone.utc) + timedelta(microseconds=-start.microsecond % 1_000_000)
    return {"device": DEVICE, "operator": OPERATOR, "env_ref": row["环境摘要"] or None, "start": start.strftime(UTC),
            "end": stop.astimezone(timezone.utc).strftime(UTC)}


def bindings(pe_path: Path, pw_path: Path) -> dict:
    env_ref, receipt = pw.environment(pw.load(pe_path)), pw.load(pw_path)
    problems = pw.verify(receipt, env_ref)
    if problems or receipt["conclusion"] != "pass":
        raise ValueError("PW 回执未通过：" + ("；".join(problems) or "结论不是 pass"))
    return {"env_ref": env_ref, "pw_sha256": pe.text_sha256(pw_path)}


# ---------- 采集 ----------

def read_gpu(timeout: float = READ_TIMEOUT_S) -> dict:
    """不查询进程名、UUID 和序列号。读取失败记为空值，不中断。"""
    code, out = pe.run(["nvidia-smi", "--id=0", "--query-gpu=memory.used,memory.free,memory.total,utilization.gpu",
                        "--format=csv,noheader,nounits"], timeout)
    parts = [pe.number(part) for part in out.strip().split(",")] if code == 0 else []
    if len(parts) != 4 or None in parts:
        parts = [None] * 4
    return dict(zip(READINGS, parts))


class Sampler:
    """在父进程按固定间隔读取设备总占用，子进程卡死或崩溃时仍能留下数据。"""

    def __init__(self, read, interval_ms, budget_s=None):
        """budget_s 是从现在起最多可采集的秒数。到时停止，进行中的读取也按剩余时间限时。"""
        self.read, self.interval, self.begun, self.budget = read, interval_ms / 1000, time.perf_counter(), budget_s
        self.where, self.rows, self.stopped = (None, None), [], threading.Event()

    def take(self):
        before, at = self.where, time.perf_counter()
        reading = self.read() if self.budget is None else self.read(min(READ_TIMEOUT_S, self.left()))
        done = time.perf_counter()
        run, stage = before if before == self.where else (None, None)  # 读取期间换了阶段，不归入任何一个
        self.rows.append({"at_ms": int((at - self.begun) * 1000), "done_ms": int((done - self.begun) * 1000), "run": run, "stage": stage, **reading})
        return at

    def left(self):
        return self.begun + self.budget - time.perf_counter()

    def pause(self, at):
        """等满一个间隔。系统定时器可能提前唤醒，所以要循环。"""
        while (left := at + self.interval - time.perf_counter()) > 0 and not self.stopped.wait(left):
            pass

    def loop(self):
        while not self.stopped.is_set():
            self.pause(self.take())

    def count(self, number):
        self.stopped.clear()
        for index in range(number):
            if self.budget is not None and self.left() <= 0:
                break
            at = self.take()
            if index + 1 < number:
                self.pause(at)
        rows, self.rows = self.rows, []
        return rows


def execute(sampler: Sampler, job: dict, heartbeat_s: float, module="packages.B.PM.worker", log=subprocess.DEVNULL,
            reserve_s: float = 0, note=lambda message: None) -> list[dict]:
    """启动一个子进程并收集各阶段。超时只终止这个子进程。

    采样器设有期限时，剩余时间不足 reserve_s 就终止并记为 deadline。其他类型的消息交给 note。
    """
    lines, runs, stage = queue.Queue(), [], None
    child = subprocess.Popen([sys.executable, "-B", "-m", module], cwd=ROOT, env=pe.probe_environment(),
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)

    def pump():
        for line in child.stdout:
            lines.put(line)
        lines.put(None)

    def close(kind):
        """子进程没有自己报告结局时，由父进程补记。"""
        if not runs:
            runs.append({"run": RUNS[0], "stages": [], "step_us": [], "failure": None})
        if stage:
            runs[-1]["stages"].append({"name": stage, "status": "failed", "us": None, "allocated": None, "reserved": None})
        runs[-1]["failure"] = {"kind": kind, "stage": stage}

    pumping = threading.Thread(target=pump, daemon=True)
    pumping.start()
    watch = threading.Thread(target=sampler.loop, daemon=True)
    watch.start()
    limit, done = STARTUP_S, False
    try:
        try:
            child.stdin.write(json.dumps(job).encode() + b"\n")
            child.stdin.close()
        except OSError:  # 子进程已退出，下面会按 crash 记录
            pass
        while True:
            spare = limit if sampler.budget is None else sampler.left() - reserve_s
            if spare <= 0:
                close("deadline")
                break
            try:
                line = lines.get(timeout=min(limit, spare))
            except queue.Empty:
                if spare < limit:
                    continue  # 回到循环开头，按到期处理
                close("hang")
                break
            if line is None:
                if not done and not (runs and runs[-1]["failure"]):
                    close("crash")
                break
            if not line.startswith(MARK.encode()):
                continue
            message, limit = json.loads(line[len(MARK):]), heartbeat_s
            kind = message["type"]
            if kind in ("begin", "reused") and (not runs or runs[-1]["run"] != message["run"]):
                runs.append({"run": message["run"], "stages": [], "step_us": [], "failure": None})
            if kind == "begin":
                stage = message["stage"]
                sampler.where = (message["run"], stage)
            elif kind == "step":
                runs[-1]["step_us"].append(message["us"])
            elif kind in ("end", "failed", "reused"):
                runs[-1]["stages"].append({"name": message["stage"], "status": {"end": "done"}.get(kind, kind),
                                           **{key: message.get(key) for key in ("us", "allocated", "reserved")}})
                if kind == "failed":
                    runs[-1]["failure"] = {"kind": message["kind"], "stage": message["stage"]}
                stage, sampler.where = None, (None, None)
            elif kind == "done":
                done = True
            elif kind != "hello":
                note(message)
    finally:
        try:
            code = child.wait(timeout=30 if done else 0)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            code = None
        if done and code != 0:  # 阶段都完成了，但退出时崩溃或卡住
            close("hang" if code is None else "crash")
        pumping.join()
        child.stdout.close()
        sampler.stopped.set()
        watch.join()
        sampler.where = (None, None)  # 崩溃或卡死时没有结束消息，收尾采样不得算进原阶段
    return runs


# ---------- 汇总与核对（纯函数，verify 会重放） ----------

def median(values):
    return int(statistics.median(values)) if values else None


def known(samples, name):
    return [item[name] for item in samples if item[name] is not None]


def spilled(run: dict, samples: list[dict]) -> bool:
    """PX 第二节的“疑似溢出”：后续步明显变慢，或去噪时设备占用持续接近上限。"""
    steps = run["step_us"]
    if len(steps) > 2 and statistics.median(steps[2:]) > SPILL_STEP_RATIO * steps[1]:
        return True
    streak = 0
    for item in samples:
        inside = (item["run"], item["stage"]) == (run["run"], "denoise") and item["used_mib"] is not None
        streak = streak + 1 if inside and item["used_mib"] * 100 > SPILL_USED_PCT * item["total_mib"] else 0
        if streak == SPILL_SAMPLES:
            return True
    return False


def summarize(facts: dict) -> dict:
    before, samples = median(known(facts["idle"], "used_mib")), facts["samples"]
    after = median(known(facts["idle_after"], "used_mib"))
    rows = []
    for run in facts["runs"]:
        for stage in run["stages"]:
            inside = known([s for s in samples if (s["run"], s["stage"]) == (run["run"], stage["name"])], "used_mib")
            peak = max(inside, default=None)
            rows.append({"run": run["run"], "stage": stage["name"], "status": stage["status"], "us": stage["us"],
                         "allocated": stage["allocated"], "reserved": stage["reserved"], "device_samples": len(inside),
                         "device_peak_mib": peak,
                         "above_idle_mib": None if None in (peak, before) else peak - before})
    return {"idle_used_mib": before, "idle_free_min_mib": min(known(facts["idle"], "free_mib"), default=None),
            "left_behind_mib": None if None in (before, after) else after - before, "stages": rows}


def check_facts(facts: dict, idle_count: int, with_runs: bool) -> list[dict]:
    checks, idle = [], facts["idle"]

    def add(name, ok):
        checks.append({"id": name, "status": "not_run" if ok is None else "pass" if ok else "fail"})

    def steady(samples):
        # 末尾补上最后一次读取的完成时间，这次读取过久也算间断
        times = [item["at_ms"] for item in samples] + [item["done_ms"] for item in samples[-1:]]
        return None not in [item["used_mib"] for item in samples] and all(b - a <= MAX_GAP_MS for a, b in zip(times, times[1:]))

    sampled = len(idle) == idle_count and steady(idle)
    add("idle_sampled", sampled or None)
    add("idle_quiet", all(item["utilization_pct"] <= pe.IDLE_MAX_UTILIZATION for item in idle) if sampled else None)
    add("idle_free", all(item["free_mib"] >= MIN_FREE_MIB for item in idle) if sampled else None)
    if with_runs:
        runs = facts["runs"]
        failed = any(run["failure"] for run in runs)
        whole = [run["run"] for run in runs] == list(RUNS) and all(
            [stage["name"] for stage in run["stages"]] == list(STAGES) and len(run["step_us"]) == STEPS for run in runs)
        add("stages", False if failed else whole or None)
        add("no_spill", not any(spilled(run, facts["samples"]) for run in runs) if whole else None)
        after = facts["idle_after"]
        # 三段连成一条时间线，段与段之间的空白也算间断。缺测只能是 not_run，记录仍可复算
        add("sampling", (bool(facts["samples"]) and len(after) == idle_count and steady([*idle, *facts["samples"], *after])) or None)
    return checks


def conclude(checks: list[dict], good: str) -> str:
    states = {item["status"] for item in checks}
    return "fail" if "fail" in states else "incomplete" if "not_run" in states else good


def evaluate(kind: str, facts: dict) -> tuple[dict, list[dict], str]:
    checks = check_facts(facts, PLANS[kind]["idle_count"], kind == "rehearsal")
    return summarize(facts), checks, conclude(checks, {"idle": "ready", "rehearsal": "rehearsal_ok"}[kind])


def source_digests() -> dict[str, str]:
    return {name: pe.text_sha256(ROOT / name) for name in SOURCES}


def build(kind: str, facts: dict, created: datetime, bound: dict | None = None) -> dict:
    summary, checks, conclusion = evaluate(kind, facts)
    bound = bound or {"env_ref": None, "pw_sha256": None}
    return {"record_version": RECORD_VERSION, "kind": kind, "synthetic": kind == "rehearsal", "created_at": created.strftime(UTC),
            **bound, "sources": source_digests(), "conclusion": conclusion, "checks": checks, "summary": summary, "facts": facts}


def booked_sampler(reservation: dict, interval_ms: int) -> tuple[Sampler, datetime]:
    """期限为预约结束。再留一个余量，供终止超时的 nvidia-smi。"""
    created = datetime.now(timezone.utc)
    end = datetime.strptime(reservation["end"], UTC).replace(tzinfo=timezone.utc)
    return Sampler(read_gpu, interval_ms, (end - created).total_seconds() - 2 * MARGIN_S), created


def record_idle(bound: dict, reservation: dict) -> dict:
    plan = PLANS["idle"]
    sampler, created = booked_sampler(reservation, plan["interval_ms"])
    idle = sampler.count(plan["idle_count"])
    return build("idle", {"reservation": reservation, "idle": idle, "runs": [], "samples": [], "idle_after": []}, created, bound)


def record_rehearsal(fault=None, heartbeat_s=HEARTBEAT_S, read=None) -> dict:
    created, plan = datetime.now(timezone.utc), PLANS["rehearsal"]
    sampler = Sampler(None, plan["interval_ms"])

    def fake():
        used = 500 + {"denoise": 3400, "decode": 2000}.get(sampler.where[1], 0)
        return dict(zip(READINGS, (used, 8000 - used, 8188, 0)))

    sampler.read = read or fake
    idle = sampler.count(plan["idle_count"])
    runs = execute(sampler, {"fault": fault or {}}, heartbeat_s)
    samples, sampler.rows = sampler.rows, []
    after = sampler.count(plan["idle_count"])
    return build("rehearsal", {"reservation": None, "idle": idle, "runs": runs, "samples": samples, "idle_after": after}, created)


# ---------- 复算 ----------

class Malformed(ValueError):
    """说明只含字段名，不含记录里的值。"""


def need(ok, what):
    if not ok:
        raise Malformed(f"记录结构无效：{what}")


def keys(node, names, what):
    need(isinstance(node, dict) and set(node) == set(names), f"{what} 的字段")


def natural(value):  # bool 是 int 的子类，须排除
    return type(value) is int and value >= 0


def digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def moment(value, what) -> datetime:
    need(isinstance(value, str) and re.fullmatch(r"[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z", value), what)
    try:
        return datetime.strptime(value, UTC)
    except ValueError:
        raise Malformed(f"记录结构无效：{what}") from None


def check_samples(items, what, interval_ms, inside=False):
    """采集端保证间隔不短于设定值，读取依次进行。更密或重叠的时间只能是改过的。"""
    need(isinstance(items, list), what)
    earliest, last_done = 0, 0
    for item in items:
        keys(item, ("at_ms", "done_ms", "run", "stage", *READINGS), what)
        at, done = item["at_ms"], item["done_ms"]
        need(natural(at) and natural(done) and max(earliest, last_done) <= at <= done, f"{what} 采样时间")
        earliest, last_done = at + interval_ms - 1, done  # 取整到毫秒，差值可能少 1
        place = (item["run"], item["stage"])
        need(place == (None, None) or inside and place[0] in RUNS and place[1] in STAGES, f"{what} 所属阶段")
        values = [item[name] for name in READINGS]
        if values != [None] * 4:
            need(all(map(natural, values)), f"{what} 读数须为非负整数")
            used, free, total, busy = values
            need(total == GPU["gpu_total_mib"], f"{what} 显存总量须与 PE 期望值相同")
            # 驱动会预留一部分，所以合计可以小于总量，不能大于总量
            need(used + free <= total + ROUNDING_MIB and max(used, free) <= total and busy <= 100, f"{what} 读数互相矛盾")


def check_run(run, position):
    keys(run, ("run", "stages", "step_us", "failure"), "runs")
    need(run["run"] == RUNS[position], "runs 顺序")
    stages, failure = run["stages"], run["failure"]
    need(isinstance(stages, list) and isinstance(run["step_us"], list) and all(map(natural, run["step_us"])), "stages 或 step_us")
    for stage, name in zip(stages, STAGES):
        keys(stage, ("name", "status", "us", "allocated", "reserved"), "stages")
        need(stage["name"] == name, "stages 顺序")
        numbers = [stage[key] for key in ("us", "allocated", "reserved")]
        if stage["status"] == "reused":
            need(run["run"] == "warm" and name in REUSABLE and numbers == [None] * 3, "stages 沿用标记")
        else:
            need(stage["status"] in ("done", "failed"), "stages status")
            partial = stage["status"] == "failed"
            need(all(natural(value) or partial and value is None for value in numbers), "stages 数值")
            need(None in numbers[1:] or numbers[1] <= numbers[2], "已分配峰值不得大于保留峰值")
        if name == "denoise" and stage["us"] is not None:
            need(sum(run["step_us"]) <= stage["us"], "逐步耗时之和不得大于去噪耗时")
    need(len(stages) <= len(STAGES) and len(run["step_us"]) <= STEPS, "stages 或 step_us 数量")
    need(not run["step_us"] or len(stages) > STAGES.index("denoise"), "没有去噪阶段却有逐步耗时")
    broken = [stage["name"] for stage in stages if stage["status"] == "failed"]
    if failure is None:
        need(not broken, "有失败阶段却没有失败类别")
    else:
        keys(failure, ("kind", "stage"), "failure")
        need(failure["kind"] in KINDS and broken == ([failure["stage"]] if failure["stage"] else []), "failure")
        need(not broken or stages[-1]["status"] == "failed", "失败之后仍有阶段")


def check_timeline(facts: dict, interval_ms: int) -> None:
    """核对三段采样和各次运行。"""
    for name in ("idle", "samples", "idle_after"):
        check_samples(facts[name], name, interval_ms, inside=name == "samples")
    parts = [facts[name] for name in ("idle", "samples", "idle_after") if facts[name]]
    need(all(a[-1]["done_ms"] <= b[0]["at_ms"] for a, b in zip(parts, parts[1:])), "三段采样的先后顺序")
    need(isinstance(facts["runs"], list) and len(facts["runs"]) <= len(RUNS), "runs")
    for position, run in enumerate(facts["runs"]):
        check_run(run, position)
    need(all(run["failure"] is None for run in facts["runs"][:-1]), "失败之后仍有运行")


def check_binding(record: dict, created: datetime) -> None:
    """真实记录须绑定 PE、PW 回执和一段覆盖全部采样的预约。"""
    env_ref, facts = record["env_ref"], record["facts"]
    need(isinstance(env_ref, str) and env_ref.startswith("env:") and digest(env_ref[4:]), "env_ref")
    need(digest(record["pw_sha256"]), "pw_sha256")
    booked = facts["reservation"]
    keys(booked, ("device", "operator", "env_ref", "start", "end"), "reservation")
    need((booked["device"], booked["operator"]) == (DEVICE, OPERATOR), "预约的设备或操作人")
    need(booked["env_ref"] in (None, env_ref), "预约的环境摘要与 env_ref 不同")
    start, end = (moment(booked[name], f"reservation {name}") for name in ("start", "end"))
    last = max((facts[name][-1]["done_ms"] for name in ("idle", "samples", "idle_after") if facts[name]), default=0)
    need(start <= created and created + timedelta(milliseconds=last, seconds=MARGIN_S) <= end, "采集时间超出预约时段")


def check_shape(record: dict) -> None:
    keys(record, FIELDS, "记录")
    kind = record["kind"]
    need(isinstance(kind, str) and kind in PLANS, "kind")
    need(record["synthetic"] is (kind == "rehearsal"), "synthetic 与 kind 不符")
    created, facts = moment(record["created_at"], "created_at"), record["facts"]
    keys(record["sources"], SOURCES, "sources")
    need(all(map(digest, record["sources"].values())), "sources 摘要")
    keys(facts, ("reservation", "idle", "runs", "samples", "idle_after"), "facts")
    check_timeline(facts, PLANS[kind]["interval_ms"])
    if kind == "rehearsal":
        need(record["env_ref"] is None and record["pw_sha256"] is None and facts["reservation"] is None, "演练不得绑定真实回执或预约")
        return
    need(not (facts["runs"] or facts["samples"] or facts["idle_after"]), "空载记录不得含运行数据")
    check_binding(record, created)


def verify(record, bound: dict | None = None) -> list[str]:
    if not isinstance(record, dict) or record.get("record_version") != RECORD_VERSION:
        return ["记录版本不受支持"]
    try:
        check_shape(record)
        now = source_digests()
        problems = [f"{name} 与本地文件不同" for name in SOURCES if record["sources"][name] != now[name]]
        for name, value in zip(("summary", "checks", "conclusion"), evaluate(record["kind"], record["facts"])):
            # 按文本比较，避免 True 与 1、1.0 与 1 被当作相同
            if json.dumps(value, sort_keys=True) != json.dumps(record[name], sort_keys=True):
                problems.append(f"{name} 无法复现")
        if bound:
            problems += [f"{name} 与所给回执不同" for name in bound if record[name] != bound[name]]
        return problems
    except Malformed as error:
        return [str(error)]
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        return ["记录结构不完整，无法复算"]


def check_output(out: Path) -> None:
    """源码可能是没有 .git 的解压副本，所以除了查 .git，还要直接比对源码根目录。"""
    if out.is_relative_to(ROOT):
        raise ValueError("记录不得写入源码目录")
    if out.exists() or any((parent / ".git").exists() for parent in out.parents):
        raise ValueError("记录须是新文件，并放在仓库之外")


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="PM 峰值与耗时基线。本版没有真实推理入口")
    commands = parser.add_subparsers(dest="command", required=True)
    idle = commands.add_parser("idle", help="在预约时段内采集空载基线")
    idle.add_argument("--reservations", type=Path, default=RESERVATIONS)
    rehearsal = commands.add_parser("rehearse", help="用虚构设备演练，不接触 GPU")
    check = commands.add_parser("verify", help="只凭记录复算")
    check.add_argument("record", type=Path)
    for command in (idle, check):
        command.add_argument("--pe", type=Path, required=command is idle, help="同一台机器的 PE 回执")
        command.add_argument("--pw", type=Path, required=command is idle, help="同一环境的 PW 回执")
    for command in (idle, rehearsal):
        command.add_argument("--out", type=Path, required=True, help="仓库之外的新文件")
    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            if bool(args.pe) != bool(args.pw):
                raise ValueError("--pe 和 --pw 须同时给出")
            record = pw.load(args.record)
            problems = verify(record, bindings(args.pe, args.pw) if args.pe else None)
            if problems:
                print("；".join(problems))
                return 1
        else:
            out = args.out.resolve()
            check_output(out)
            if args.command == "idle":
                plan, bound = PLANS["idle"], bindings(args.pe, args.pw)
                with args.reservations.open(encoding="utf-8-sig", newline="") as handle:
                    rows = list(csv.DictReader(handle))
                seconds = plan["idle_count"] * plan["interval_ms"] // 1000 + READ_TIMEOUT_S
                record = record_idle(bound, slot(rows, datetime.now(timezone.utc), seconds, bound["env_ref"]))
            else:
                record = record_rehearsal()
            problems = verify(record)
            if problems:
                raise ValueError("新记录未通过自检：" + "；".join(problems))
            pe.write_receipt(record, out)
    except (ValueError, OSError, KeyError, TypeError, OverflowError, RecursionError) as error:
        print(f"拒绝执行：{error if type(error) is ValueError else type(error).__name__}", file=sys.stderr)
        return 2
    for item in record["checks"]:
        print(f"{item['status']:8} {item['id']}")
    print(f"复算一致，结论 {record['conclusion']}。" + ("虚构数据，不是实测证据" if record["synthetic"] else "只是空载基线，不代表 PM 通过"))
    return int(record["conclusion"] not in ("ready", "rehearsal_ok"))


if __name__ == "__main__":
    sys.exit(main())

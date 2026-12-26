"""PM 本机 S0 分阶段计量：前置检查、启动推理子进程、可复算记录。

plan       显示计划编号和固定参数
preflight  逐条列出前置条件是否满足。只读文件，不接触显卡，不读权重
rehearse   用虚构数据走完整个流程，不导入 torch
measure    真实计量。只由 A 在 Windows 本机、PM 独占预约时段内运行
verify     只凭记录复算

measure 的最好结论是 measured，只表示数据齐全。PM 是否签收由负责人决定，也不代表 PI 已开始。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from packages.B.PE import env_fingerprint as pe  # noqa: E402
from packages.B.PM import baseline as pm, s0_worker as child  # noqa: E402
from packages.B.PM.baseline import Malformed, digest, keys, moment, natural, need  # noqa: E402
from packages.B.PM.worker import RUNS, STEPS  # noqa: E402
from packages.B.PW import check_weights as pw  # noqa: E402

RECORD_VERSION = "pm-s0-record 0.1"
SOURCES = tuple(dict.fromkeys((
    "packages/B/PM/s0.py", "packages/B/PM/s0_worker.py", *pm.SOURCES, "packages/A/GPU/run.py", "packages/A/GPU/analysis.py",
    "packages/A/GPU/preflight.py", "packages/A/GPU/weights.py", "packages/A/GPU/models.json", "packages/A/GPU/technical.json")))
KINDS = {"s0-rehearsal": {"idle_count": 5, "interval_ms": 100}, "s0-measure": {"idle_count": 30, "interval_ms": 1000}}
GOOD = {"s0-rehearsal": "rehearsal_ok", "s0-measure": "measured"}
FIELDS = ("record_version", "kind", "synthetic", "created_at", "plan_id", "env_ref", "pw_sha256", "sources", "conclusion", "checks",
          "summary", "facts")
FACTS = ("reservation", "weights", "cap_mib", "idle", "runs", "samples", "idle_after", "evidence")
# 以下各项是初始设定，待本机数据校准
HEADROOM_MIB = 512  # PyTorch 的上限不含 CUDA 运行库和驱动开销，所以从空闲量里先扣掉
MEASURE_S = 1800  # 冷热两次的总时限
STAGE_S = 300  # 超过这个时间没有新消息即判为卡死
WEIGHTS_FRESH_S = 300  # 权重重新核验到开始采集的最长间隔
AFTER_S = 45  # 留给终止子进程和收尾采样
SKEW_MS = 1000  # 子进程计时与父进程采样之间允许的偏差，含消息延迟
DURATION_S = 2 * KINDS["s0-measure"]["idle_count"] + MEASURE_S + AFTER_S  # 整次采集的期限


def config() -> dict:
    return json.loads(child.CONFIG.read_text(encoding="utf-8"))


def source_digests() -> dict[str, str]:
    return {name: pe.text_sha256(ROOT / name) for name in SOURCES}


def plan() -> dict:
    """同一编号表示代码、参数和输入都相同。"""
    limits = {"headroom_mib": HEADROOM_MIB, "min_free_mib": pm.MIN_FREE_MIB, "measure_s": MEASURE_S, "stage_s": STAGE_S,
              "weights_fresh_s": WEIGHTS_FRESH_S, "after_s": AFTER_S, "skew_ms": SKEW_MS}
    settings = config()
    body = {"arm": "N", "runs": list(RUNS), "offload": settings["offload"], "steps_run": STEPS, "limits": limits,
            "input_sha256": hashlib.sha256(child.INPUT.read_bytes()).hexdigest(), "sources": source_digests()}
    return {"plan_id": "pms0:" + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest(), **body, "config": settings}


def cap(idle: list[dict], count: int) -> int | None:
    """本组开始前按最低空闲量算定一次，冷热共用，中途不重算。读数不全时不给上限。"""
    free = pm.known(idle, "free_mib")
    return max(0, min(free) - HEADROOM_MIB) if len(free) == len(idle) == count else None


def least_allocated() -> dict[str, int]:
    """各阶段已分配峰值的必要下限，单位字节。只由清单里的文件大小推出，低于它说明模型没有进显存或读数无效。

    文本：较大的编码器须整个进显存。VAE：文件是 FP16，按 FP32 加载，所以加倍。
    去噪：主干分为 3 个下采样块、1 个中间块、3 个上采样块和其余部分，共 8 份，最大的一份不小于平均值。
    留 1% 给文件头等非权重内容。这只是必要条件，不是预期峰值。
    """
    size = {row["path"].split("/")[0]: row["bytes"] for row in pw.weights.files()
            if row["repo"].endswith("/" + child.BASE) and row["path"].endswith(".safetensors")}
    vae = 2 * size["vae"]
    return {name: value * 99 // 100 for name, value in {
        "text": max(size["text_encoder"], size["text_encoder_2"]), "encode": vae, "denoise": size["unet"] // 8, "decode": vae}.items()}


# ---------- 核对（纯函数，verify 会重放） ----------

def before(facts: dict, count: int) -> list[dict]:
    """启动推理前必须全部通过的检查。"""
    limit = facts["cap_mib"]
    state = "not_run" if limit is None else "pass" if limit >= pm.MIN_FREE_MIB else "fail"
    return pm.check_facts(facts, count, False) + [{"id": "cap", "status": state}]


def ready(checks: list[dict]) -> bool:
    return all(item["status"] == "pass" for item in checks)


def evaluate(kind: str, facts: dict) -> tuple[dict, list[dict], str]:
    count, runs, seen = KINDS[kind]["idle_count"], facts["runs"], facts["evidence"]
    checks = before(facts, count)
    checks += pm.check_facts(facts, count, True)[3:]  # 前三项是空载检查，已在 before 里
    whole = checks[4]["status"] == "pass"  # stages

    def add(name, ok):
        checks.append({"id": name, "status": "not_run" if ok is None else "pass" if ok else "fail"})

    full = whole and all(set(item["digests"]) == set(child.DIGESTS) and set(item["load_us"]) == set(child.LOADS)
                         and item["effective"] is not None for item in seen)
    add("evidence", full or None)
    wanted = json.dumps(child.expected_effective(config(), facts["cap_mib"]), sort_keys=True)
    add("effective", all(json.dumps(item["effective"], sort_keys=True) == wanted for item in seen) if full else None)
    add("repeatable", all(seen[0]["digests"][name] == seen[1]["digests"][name] for name in child.REPEATED) if full else None)
    peaks = [stage["reserved"] for run in runs for stage in run["stages"] if stage["reserved"] is not None]
    add("within_cap", max(peaks) <= facts["cap_mib"] * pe.MIB if whole else None)
    least = least_allocated()
    add("gpu_peaks", all(stage["allocated"] >= least.get(stage["name"], 0) for run in runs for stage in run["stages"]) if whole else None)
    add("timing", all(value > 0 for run, item in zip(runs, seen) for value in (*run["step_us"], *item["load_us"].values())) if full else None)
    summary = {**pm.summarize(facts), "cap_mib": facts["cap_mib"], "reserved_peak": max(peaks, default=None),
               "same_output": seen[0]["digests"]["output"] == seen[1]["digests"]["output"] if full else None}
    return summary, checks, pm.conclude(checks, GOOD[kind])


def build(kind: str, facts: dict, created: datetime, bound: dict) -> dict:
    summary, checks, conclusion = evaluate(kind, facts)
    now = plan()
    return {"record_version": RECORD_VERSION, "kind": kind, "synthetic": kind == "s0-rehearsal", "created_at": created.strftime(pm.UTC),
            "plan_id": now["plan_id"], **bound, "sources": now["sources"], "conclusion": conclusion, "checks": checks,
            "summary": summary, "facts": facts}


# ---------- 执行 ----------

def launch(sampler: pm.Sampler, job: dict, log, heartbeat_s: float, reserve_s: float) -> tuple[list[dict], list[dict]]:
    evidence = {}

    def note(message):
        item = evidence.setdefault(message["run"], {"run": message["run"], "digests": {}, "load_us": {}, "effective": None})
        if message["type"] == "digest":
            item["digests"][message["name"]] = message["value"]
        elif message["type"] == "load":
            item["load_us"][message["name"]] = message["us"]
        elif message["type"] == "effective":
            item["effective"] = message["value"]

    runs = pm.execute(sampler, job, heartbeat_s, "packages.B.PM.s0_worker", log, reserve_s, note)
    blank = {"digests": {}, "load_us": {}, "effective": None}
    return runs, [evidence.get(run["run"], {"run": run["run"], **blank}) for run in runs]


def collect(kind: str, sampler: pm.Sampler, created: datetime, bound: dict, reservation, weights, job: dict, log,
            heartbeat_s: float, reserve_s: float) -> dict:
    """空载采样、判定、运行、收尾采样。空载或上限不合格时不启动子进程。"""
    count = KINDS[kind]["idle_count"]
    idle = sampler.count(count)
    pm.check_samples(idle, "idle", KINDS[kind]["interval_ms"])  # 显存总量不符说明不是约定的显卡，不得启动
    facts = {"reservation": reservation, "weights": weights, "cap_mib": cap(idle, count), "idle": idle, "runs": [], "samples": [],
             "idle_after": [], "evidence": []}
    if ready(before(facts, count)):
        facts["runs"], facts["evidence"] = launch(sampler, {**job, "cap_mib": facts["cap_mib"], "input_sha256": plan()["input_sha256"]}, log, heartbeat_s, reserve_s)
        facts["samples"], sampler.rows = sampler.rows, []
        facts["idle_after"] = sampler.count(count)
    return build(kind, facts, created, bound)


def rehearse(fault=None, heartbeat_s: float = 60, used_mib: int = 500, budget_s=None, reserve_s: float = 0) -> dict:
    sampler = pm.Sampler(None, KINDS["s0-rehearsal"]["interval_ms"], budget_s)

    def fake(_timeout=None):
        used = used_mib + {"denoise": 3100, "decode": 2000}.get(sampler.where[1], 0)
        return dict(zip(pm.READINGS, (used, 7958 - used, 8188, 0)))

    sampler.read = fake
    return collect("s0-rehearsal", sampler, datetime.now(timezone.utc), {"env_ref": None, "pw_sha256": None}, None, None,
                   {"kit": "fake", "fault": fault or {}}, subprocess.DEVNULL, heartbeat_s, reserve_s)


def booking(table: Path, env_ref: str) -> dict:
    with table.open(encoding="utf-8-sig", newline="") as handle:
        return pm.slot(list(csv.DictReader(handle)), datetime.now(timezone.utc), DURATION_S, env_ref)


def measure(args, tell=print) -> dict:
    """顺序固定：计划编号、回执、预约、权重重新核验、再次核对预约、空载，最后才启动推理。"""
    if args.confirm != plan()["plan_id"]:
        raise ValueError("--confirm 与当前计划编号不同，代码、参数或输入可能已改动")
    bound = pm.bindings(args.pe, args.pw)
    booking(args.reservations, bound["env_ref"])
    fresh = pw.build_receipt(args.folder, bound["env_ref"], tell)
    if pw.verify(fresh, bound["env_ref"]) or fresh["conclusion"] != "pass":
        raise ValueError("权重重新核验未通过")
    reservation = booking(args.reservations, bound["env_ref"])  # 读完 12 GB 后，剩余时段可能已经不够
    sampler, created = pm.booked_sampler(reservation, KINDS["s0-measure"]["interval_ms"])
    job = {"kit": "s0", "folder": str(args.folder.resolve()), "out": str(args.out.resolve())}
    sampler.budget = min(sampler.budget, DURATION_S)  # 预约可能比总时限长，取较短者
    with open(args.out.with_suffix(".log"), "xb") as log:  # 含本机路径，只留在本机
        return collect("s0-measure", sampler, created, bound, reservation, fresh, job, log, STAGE_S, AFTER_S)


# ---------- 复算 ----------

def check_durations(facts: dict, interval_ms: int) -> None:
    """用父进程的采样时间核对子进程报告的阶段耗时。两边时钟不同，但量的是同一段时间，相差不应超过 SKEW_MS。"""
    stages = [((run["run"], stage["name"]), (stage["us"] or 0) / 1000, stage["us"] is not None) for run in facts["runs"] for stage in run["stages"]]
    samples, position = facts["samples"], {place: index for index, (place, _, _) in enumerate(stages)}
    owners = [position.get((item["run"], item["stage"])) for item in samples]
    need(all(owner is not None or item["stage"] is None for owner, item in zip(owners, samples)), "采样标注了没有执行的阶段")
    marked = [owner for owner in owners if owner is not None]
    need(marked == sorted(marked), "采样所属阶段的先后顺序")
    if not stages:
        return
    begin = facts["idle"][-1]["done_ms"]  # 子进程在空载采样之后启动，在收尾采样之前结束
    finish = facts["idle_after"][0]["at_ms"] if facts["idle_after"] else (samples[-1]["done_ms"] if samples else begin) + interval_ms
    # 首尾补上边界，每次采样写成 (开始, 完成)
    spans = [(begin, begin), *((item["at_ms"], item["done_ms"]) for item in samples), (finish, finish)]
    widest = max(right[1] - left[0] for left, right in zip(spans, spans[1:]))
    for index, (_, spent, timed) in enumerate(stages):
        own = [k for k, owner in enumerate(owners, 1) if owner == index]
        # 没有采到的阶段一定落在相邻两次采样之间。采到的阶段夹在它前后两次采样之间
        most = spans[own[-1] + 1][1] - spans[own[0] - 1][0] if own else widest
        need(spent <= most + SKEW_MS, "阶段耗时超出采样所见的时间")
        need(not (own and timed) or spent >= spans[own[-1]][1] - spans[own[0]][0] - SKEW_MS, "阶段耗时短于采样所见的时间")
    for first in range(len(stages)):  # 任意连续几个阶段的合计，也不得超出前后阶段的采样所限定的时间
        left = max((spans[k][1] for k, owner in enumerate(owners, 1) if owner is not None and owner < first), default=begin)
        total = 0
        for last in range(first, len(stages)):
            total += stages[last][1]
            right = min((spans[k][0] for k, owner in enumerate(owners, 1) if owner is not None and owner > last), default=finish)
            need(total <= right - left + SKEW_MS, "多个阶段的合计耗时超出采样所见的时间")


def check_evidence(items: list, runs: list, input_sha256: str) -> None:
    need(isinstance(items, list) and len(items) == len(runs), "evidence 件数")
    for item, run in zip(items, runs):
        keys(item, ("run", "digests", "load_us", "effective"), "evidence")
        need(item["run"] == run["run"], "evidence 顺序")
        need(isinstance(item["digests"], dict) and set(item["digests"]) <= set(child.DIGESTS)
             and all(map(digest, item["digests"].values())), "evidence digests")
        # 摘要不符时子进程不回报摘要，记为 condition 失败，所以出现的摘要必须等于计划值
        need(item["digests"].get("input", input_sha256) == input_sha256, "输入摘要与计划不同")
        need(isinstance(item["load_us"], dict) and set(item["load_us"]) <= set(child.LOADS)
             and all(map(natural, item["load_us"].values())), "evidence load_us")
        need(item["effective"] is None or isinstance(item["effective"], dict), "evidence effective")
        spent = {stage["name"]: stage["us"] for stage in run["stages"] if stage["us"] is not None}
        need(all(stage["status"] != "reused" for stage in run["stages"]), "S0 不沿用任何阶段")
        for name, labels in child.FakeKit.LOADS.items():  # 各模型在哪个阶段加载，两种执行方式相同
            if name in spent:
                need(sum(item["load_us"].get(label, 0) for label in labels) <= spent[name], "加载耗时大于所在阶段")


def check_shape(record: dict) -> None:
    keys(record, FIELDS, "记录")
    kind, facts = record["kind"], record["facts"]
    need(isinstance(kind, str) and kind in KINDS, "kind")
    need(record["synthetic"] is (kind == "s0-rehearsal"), "synthetic 与 kind 不符")
    created = moment(record["created_at"], "created_at")
    keys(record["sources"], SOURCES, "sources")
    keys(facts, FACTS, "facts")
    pm.check_timeline(facts, KINDS[kind]["interval_ms"])
    count = KINDS[kind]["idle_count"]
    need(facts["cap_mib"] is None or natural(facts["cap_mib"]), "cap_mib")
    need(facts["cap_mib"] == cap(facts["idle"], count), "cap_mib 与空载读数不符")
    need(ready(before(facts, count)) or not (facts["runs"] or facts["samples"] or facts["idle_after"]), "空载不合格却有运行数据")
    check_evidence(facts["evidence"], facts["runs"], plan()["input_sha256"])
    if facts["runs"]:
        check_durations(facts, KINDS[kind]["interval_ms"])
    if kind == "s0-rehearsal":
        need(record["env_ref"] is None and record["pw_sha256"] is None and facts["reservation"] is None and facts["weights"] is None,
             "演练不得绑定真实回执、预约或权重")
        return
    pm.check_binding(record, created)
    last = max(item["done_ms"] for name in ("idle", "samples", "idle_after") for item in facts[name])
    need(last <= (DURATION_S + pm.MARGIN_S) * 1000, "采集超过总期限")
    fresh = facts["weights"]
    need(not pw.verify(fresh, record["env_ref"]) and fresh["conclusion"] == "pass", "权重重新核验")
    age = created - moment(fresh["created_at"], "权重核验时间")
    need(timedelta(0) <= age <= timedelta(seconds=WEIGHTS_FRESH_S), "权重核验与采集的间隔")


def verify(record, bound: dict | None = None) -> list[str]:
    if not isinstance(record, dict) or record.get("record_version") != RECORD_VERSION:
        return ["记录版本不受支持"]
    try:
        check_shape(record)
        now = plan()
        problems = [f"{name} 与本地文件不同" for name in SOURCES if record["sources"][name] != now["sources"][name]]
        if record["plan_id"] != now["plan_id"]:
            problems.append("计划编号不同")
        for name, value in zip(("summary", "checks", "conclusion"), evaluate(record["kind"], record["facts"])):
            if json.dumps(value, sort_keys=True) != json.dumps(record[name], sort_keys=True):
                problems.append(f"{name} 无法复现")
        if bound:
            problems += [f"{name} 与所给回执不同" for name in bound if record[name] != bound[name]]
        return problems
    except Malformed as error:
        return [str(error)]
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        return ["记录结构不完整，无法复算"]


def preflight(args) -> bool:
    """逐条报告，不在第一处停止。"""
    good, env_ref = True, None

    def step(name, action):
        nonlocal good
        try:
            result = action()
            print(f"满足    {name}")
            return result
        except (ValueError, OSError, KeyError, TypeError, RecursionError) as error:
            good = False
            print(f"未满足  {name}：{error if type(error) in (ValueError, Malformed) else type(error).__name__}")

    def folder():
        if args.folder.is_symlink() or not (args.folder / child.BASE).is_dir():
            raise ValueError("权重目录须为真实目录，下面须有三个仓库名目录")

    bound = step("PE、PW 回执", lambda: pm.bindings(args.pe, args.pw))
    env_ref = bound["env_ref"] if bound else ""
    step("PM 独占预约", lambda: booking(args.reservations, env_ref))
    step("权重目录", folder)
    print("待运行时核对  权重逐件摘要、空载占用、显存上限")
    return good


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="PM 本机 S0 分阶段计量")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan", help="显示计划编号，不接触显卡")
    looking = commands.add_parser("preflight", help="列出前置条件，不接触显卡")
    trial = commands.add_parser("rehearse", help="用虚构数据演练，不导入 torch")
    real = commands.add_parser("measure", help="真实计量，只由 A 在本机预约时段内运行")
    check = commands.add_parser("verify", help="只凭记录复算")
    check.add_argument("record", type=Path)
    for command in (looking, real, check):
        command.add_argument("--pe", type=Path, required=command is not check)
        command.add_argument("--pw", type=Path, required=command is not check)
    for command in (looking, real):
        command.add_argument("--folder", type=Path, required=True, help="权重目录")
        command.add_argument("--reservations", type=Path, default=pm.RESERVATIONS)
    for command in (trial, real):
        command.add_argument("--out", type=Path, required=True, help="仓库之外的新文件，扩展名为 .json")
    real.add_argument("--confirm", required=True, help="plan 显示的计划编号")
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            print(json.dumps(plan(), ensure_ascii=False, indent=1))
            return 0
        if args.command == "preflight":
            return int(not preflight(args))
        if args.command == "verify":
            if bool(args.pe) != bool(args.pw):
                raise ValueError("--pe 和 --pw 须同时给出")
            record = pw.load(args.record)
            problems = verify(record, pm.bindings(args.pe, args.pw) if args.pe else None)
        else:
            args.out = out = args.out.resolve()
            pm.check_output(out)
            names = [out, out.with_suffix(".log"), *(out.with_name(f"{out.stem}-{run}.png") for run in RUNS)]
            if out.suffix != ".json" or any(path.exists() for path in names):
                raise ValueError("记录须是新的 .json 文件，同名的日志和图片也不得存在")
            if not out.parent.is_dir() or args.command == "measure" and out.is_relative_to(args.folder.resolve()):
                raise ValueError("输出目录须已存在，且不在权重目录内")
            record = measure(args) if args.command == "measure" else rehearse()
            problems = verify(record)
            pe.write_receipt(record, out)  # 自检不通过也写出，免得丢掉一次真实运行的数据
    except (ValueError, OSError, KeyError, TypeError, OverflowError, RecursionError) as error:
        print(f"拒绝执行：{error if type(error) in (ValueError, Malformed) else type(error).__name__}", file=sys.stderr)
        return 2
    if problems:
        print("；".join(problems))
        return 1
    for item in record["checks"]:
        print(f"{item['status']:8} {item['id']}")
    print(f"复算一致，结论 {record['conclusion']}。" + ("虚构数据，不是实测证据" if record["synthetic"] else "PM 是否签收由负责人决定"))
    return int(record["conclusion"] not in GOOD.values())


if __name__ == "__main__":
    sys.exit(main())

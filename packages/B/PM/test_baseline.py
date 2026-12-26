"""只用自造数据，不接触 GPU，不加载模型。从仓库根目录运行：python -B -m unittest packages.B.PM.test_baseline"""
import contextlib
import copy
import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from packages.B.PE import env_fingerprint as pe
from packages.B.PM import baseline as pm, worker
from packages.B.PW import check_weights as pw
from packages.B.PW.test_check_weights import windows_facts

NOW = datetime(2027, 1, 14, 2, 0, tzinfo=timezone.utc)
BOUND = {"env_ref": "env:" + "a" * 64, "pw_sha256": "b" * 64}
SLOT = {"device": pm.DEVICE, "operator": "A", "env_ref": None, "start": "2027-01-14T01:00:00Z", "end": "2027-01-14T03:00:00Z"}


def sample(at, used=500, run=None, stage=None, busy=0):
    return {"at_ms": at, "done_ms": at + 50, "run": run, "stage": stage, "used_mib": used, "free_mib": 8188 - used, "total_mib": 8188,
            "utilization_pct": busy}


def rehearsal_facts():
    """手写的完整演练数据，结果可以手算。"""
    runs, samples = [], []
    for run in pm.RUNS:
        stages = []
        for name in pm.STAGES:
            reused = run == "warm" and name in pm.REUSABLE
            stages.append({"name": name, "status": "reused" if reused else "done", "us": None if reused else 9_000_000,
                           "allocated": None if reused else 100, "reserved": None if reused else 200})
            if not reused:
                samples += [sample(1000 * (len(samples) + k), 4000 if name == "denoise" else 900, run, name) for k in range(4)]
        runs.append({"run": run, "stages": stages, "step_us": [500_000] * pm.STEPS, "failure": None})
    for item in samples:  # 接在空载采样之后
        item.update(at_ms=item["at_ms"] + 1000, done_ms=item["done_ms"] + 1000)
    return {"reservation": None, "idle": [sample(100 * k) for k in range(5)], "runs": runs, "samples": samples,
            "idle_after": [sample(45_000 + 100 * k) for k in range(5)]}


def idle_record(edit=lambda rows: None, slot=(), created=NOW, **change):
    """edit 改动事实之后再生成汇总和结论，相当于篡改者重建了整份记录。"""
    idle = [sample(1000 * k, **change) for k in range(30)]
    edit(idle)
    facts = {"reservation": {**SLOT, **dict(slot)}, "idle": idle, "runs": [], "samples": [], "idle_after": []}
    return pm.build("idle", facts, created, BOUND)


def statuses(record):
    return {item["id"]: item["status"] for item in record["checks"]}


class MeterTest(unittest.TestCase):
    def test_sync_order_and_failure(self):
        """计时前后都要同步，峰值须在阶段开始时清零。失败时也要留下峰值，且不带错误文字。"""
        calls, told = [], []

        class Device:
            def __getattr__(self, name):
                return lambda: calls.append(name) or 7

        def clock():
            calls.append("clock")
            return 1000 * len(calls)

        def tell(name, /, **body):
            told.append((name, body))

        meter = worker.Meter(Device(), tell, clock)
        with meter.stage("cold", "text"):
            calls.append("work")
        self.assertEqual(calls, ["synchronize", "reset_peak_memory_stats", "clock", "work", "synchronize", "clock",
                                 "max_memory_allocated", "max_memory_reserved"])
        self.assertEqual(told[-1], ("end", {"run": "cold", "stage": "text", "us": 3, "allocated": 7, "reserved": 7}))
        with self.assertRaises(MemoryError), meter.stage("cold", "text"):
            raise MemoryError("/home/someone")
        self.assertEqual((told[-1][0], told[-1][1]["kind"], told[-1][1]["allocated"]), ("failed", "host_oom", 7))
        self.assertNotIn("someone", str(told))

    def test_failure_before_work_and_while_reading_peaks(self):
        """起始同步、清零或收尾读数失败时，也要报告阶段和类别。清零之前的峰值属于上一阶段，须留空。"""
        for broken, us, allocated in (("synchronize", None, None), ("reset_peak_memory_stats", None, None),
                                      ("max_memory_reserved", 1, None)):
            with self.subTest(broken):
                told, ticks = [], iter(range(0, 10_000, 1000))

                class Device:
                    def __getattr__(self, name):
                        def call():
                            if name == broken:
                                raise worker.OutOfMemoryError("/home/someone")
                            return 7
                        return call

                meter = worker.Meter(Device(), lambda name, /, **body: told.append((name, body)), lambda: next(ticks))
                with self.assertRaises(worker.OutOfMemoryError), meter.stage("cold", "text"):
                    pass
                self.assertEqual([name for name, _ in told], ["begin", "failed"])
                body = told[-1][1]
                self.assertEqual((body["stage"], body["kind"], body["allocated"]), ("text", "cuda_oom", allocated))
                self.assertEqual(body["us"] is None, us is None)


class RehearsalTest(unittest.TestCase):
    def test_complete(self):
        record = pm.record_rehearsal()
        self.assertEqual(pm.verify(record), [])
        self.assertEqual((record["conclusion"], record["synthetic"]), ("rehearsal_ok", True))
        peaks = {(row["run"], row["stage"]): row["allocated"] for row in record["summary"]["stages"]}
        self.assertEqual(peaks["cold", "denoise"], 3300 << 20)
        self.assertEqual(peaks["cold", "save"], 0)  # 上一阶段的峰值没有带过来
        self.assertIsNone(peaks["warm", "text"])

    def test_faults(self):
        """每种失败都留下类别、阶段和已完成的部分，而且记录仍可复算。"""
        cases = [("cuda_oom", "cuda_oom", True), ("host_oom", "host_oom", True), ("numeric", "numeric", True),
                 ("blank_output", "blank_output", True), ("crash", "crash", True), ("sync_oom", "cuda_oom", False), ("exit", "crash", False), ("hang", "hang", False)]
        for fault, kind, measured in cases:
            with self.subTest(fault):
                record = pm.record_rehearsal({"kind": fault, "run": "warm", "stage": "decode"}, heartbeat_s=5)
                self.assertEqual(pm.verify(record), [])
                self.assertEqual((record["conclusion"], statuses(record)["stages"]), ("fail", "fail"))
                cold, warm = record["facts"]["runs"]
                self.assertIsNone(cold["failure"])
                self.assertEqual(warm["failure"], {"kind": kind, "stage": "decode"})
                self.assertEqual(warm["stages"][-1]["allocated"] is not None, measured)
                self.assertNotIn("someone", json.dumps(record))

    def test_slow_steps_are_spill(self):
        record = pm.record_rehearsal({"kind": "slow", "run": "cold", "stage": "denoise"})
        self.assertEqual(pm.verify(record), [])
        self.assertEqual((record["conclusion"], statuses(record)["no_spill"]), ("fail", "fail"))

    def test_unreadable_gpu_is_incomplete(self):
        record = pm.record_rehearsal(read=lambda: dict.fromkeys(pm.READINGS))
        self.assertEqual(pm.verify(record), [])
        self.assertEqual(record["conclusion"], "incomplete")
        self.assertIsNone(record["summary"]["idle_used_mib"])


class JudgeTest(unittest.TestCase):
    def judge(self, facts, kind="rehearsal"):
        summary, checks, conclusion = pm.evaluate(kind, facts)
        return summary, {item["id"]: item["status"] for item in checks}, conclusion

    def test_summary(self):
        summary, _, conclusion = self.judge(rehearsal_facts())
        self.assertEqual(conclusion, "rehearsal_ok")
        row = next(r for r in summary["stages"] if r["stage"] == "denoise")
        self.assertEqual((row["device_samples"], row["device_peak_mib"], row["above_idle_mib"]), (4, 4000, 3500))
        self.assertEqual((summary["idle_used_mib"], summary["left_behind_mib"]), (500, 0))

    def test_device_spill_needs_three_in_a_row(self):
        for high, expected in ((2, "pass"), (3, "fail")):
            facts = rehearsal_facts()
            rows = [s for s in facts["samples"] if (s["run"], s["stage"]) == ("cold", "denoise")]
            for item in rows[:high]:
                item.update(used_mib=8100, free_mib=88)
            self.assertEqual(self.judge(facts)[1]["no_spill"], expected)

    def test_step_ratio_boundary(self):
        for late, expected in ((300, "pass"), (301, "fail")):
            facts = rehearsal_facts()
            facts["runs"][0]["step_us"] = [900, 100] + [late] * 10
            self.assertEqual(self.judge(facts)[1]["no_spill"], expected)

    def test_gaps_and_missing_parts(self):
        def gap(facts):
            for item in facts["samples"][10:]:  # 只测判定，不经过结构检查
                item["at_ms"] += pm.MAX_GAP_MS

        for name, change in {"采样中断": gap, "没有采样": lambda f: f["samples"].clear(), "缺热复验": lambda f: f["runs"].pop(),
                             "少一步": lambda f: f["runs"][0]["step_us"].pop(), "缺收尾": lambda f: f["idle_after"].pop(),
                             "空载不足": lambda f: f["idle"].pop()}.items():
            with self.subTest(name):
                facts = rehearsal_facts()
                change(facts)
                self.assertEqual(self.judge(facts)[2], "incomplete")

    def test_gaps_between_segments(self):
        """空载到运行、运行到收尾，以及最后一次读取，都恰好允许 3000 毫秒。"""
        def shift(rows, extra):
            for item in rows:
                item.update(at_ms=item["at_ms"] + extra, done_ms=item["done_ms"] + extra)

        for extra, expected in ((0, "rehearsal_ok"), (1, "incomplete")):
            for name in ("空载到运行", "运行到收尾", "最后一次读取"):
                with self.subTest(name, extra=extra):
                    facts = rehearsal_facts()
                    idle, samples, after = facts["idle"], facts["samples"], facts["idle_after"]
                    if name == "空载到运行":
                        shift([*samples, *after], pm.MAX_GAP_MS - (samples[0]["at_ms"] - idle[-1]["at_ms"]) + extra)
                    elif name == "运行到收尾":
                        shift(after, pm.MAX_GAP_MS - (after[0]["at_ms"] - samples[-1]["at_ms"]) + extra)
                    else:
                        after[-1]["done_ms"] = after[-1]["at_ms"] + pm.MAX_GAP_MS + extra
                    record = pm.build("rehearsal", facts, NOW)
                    self.assertEqual((pm.verify(record), record["conclusion"]), ([], expected))

    def test_idle_thresholds(self):
        for change, expected in (({}, "ready"), ({"used": 8188 - 3103}, "ready"), ({"used": 8188 - 3102}, "fail"),
                                 ({"busy": 10}, "ready"), ({"busy": 11}, "fail")):
            with self.subTest(change):
                record = idle_record(**change)
                self.assertEqual((pm.verify(record), record["conclusion"]), ([], expected))


class VerifyTest(unittest.TestCase):
    def test_tampering(self):
        base = pm.build("rehearsal", rehearsal_facts(), NOW)
        self.assertEqual(pm.verify(base), [])

        def put(*path):
            *path, value = path

            def change(record):
                for key in path[:-1]:
                    record = record[key]
                record[path[-1]] = value
            return change

        cold = ("facts", "runs", 0)
        cases = {
            "改称真实": put("synthetic", False), "整数充当布尔": put("synthetic", 1), "改称空载": put("kind", "idle"),
            "未知类型": put("kind", []), "结论": put("conclusion", "ready"), "汇总": put("summary", "idle_used_mib", 1),
            "汇总布尔": put("summary", "left_behind_mib", False), "检查项": put("checks", []), "时间": put("created_at", "2027-02-30T00:00:00Z"),
            "来源": put("sources", "packages/B/PM/worker.py", "0" * 64), "绑定真实回执": put("env_ref", BOUND["env_ref"]),
            "负占用": put("facts", "idle", 0, "used_mib", -1), "布尔占用率": put("facts", "idle", 0, "utilization_pct", True),
            "小数": put("facts", "idle", 0, "free_mib", 1.5), "占用超总量": put("facts", "idle", 0, "used_mib", 9000),
            "部分读数为空": put("facts", "idle", 0, "used_mib", None), "时间倒退": put("facts", "samples", 1, "at_ms", 0),
            "未知阶段": put("facts", "samples", 0, "stage", "train"), "已分配大于保留": put(*cold, "stages", 0, "allocated", 201),
            "步时超过阶段": put(*cold, "step_us", 0, 10**8), "冷启动沿用": put(*cold, "stages", 1, "status", "reused"),
            "隐去失败": put(*cold, "stages", 6, "status", "failed"), "虚报失败": put(*cold, "failure", {"kind": "hang", "stage": "text"}),
            "多余字段": put("facts", "note", "x"), "空记录": lambda r: r.clear(), "缺事实": lambda r: r.pop("facts"),
        }
        for name, change in cases.items():
            with self.subTest(name):
                record = copy.deepcopy(base)
                change(record)
                self.assertTrue(pm.verify(record))
        for value in (None, [], 1, "x"):
            self.assertTrue(pm.verify(value))

    def test_every_field_is_required(self):
        base = pm.build("rehearsal", rehearsal_facts(), NOW)

        def paths(node, at=()):
            if isinstance(node, dict):
                for key, child in node.items():
                    yield (*at, key)
                    yield from paths(child, (*at, key))
            elif isinstance(node, list) and node:
                yield from paths(node[0], (*at, 0))

        for path in paths(base):
            with self.subTest(path):
                record = copy.deepcopy(base)
                node = record
                for key in path[:-1]:
                    node = node[key]
                del node[path[-1]]
                self.assertTrue(pm.verify(record))

    def test_idle_binding(self):
        record = idle_record()
        self.assertEqual(pm.verify(record, BOUND), [])
        self.assertTrue(pm.verify(record, {**BOUND, "pw_sha256": "c" * 64}))
        for change in ({"created_at": "2027-01-14T03:00:00Z"}, {"env_ref": None}, {"synthetic": True}):
            self.assertTrue(pm.verify({**record, **change}))

    def test_rebuilt_idle_contradictions(self):
        """改动事实后重建汇总和结论，仍须拒绝。前四项是 A 在 867ebf9 上复现的探针。"""
        def each(**values):
            return lambda rows: [row.update(values) for row in rows]

        def one(index, **values):
            return lambda rows: rows[index].update(values)

        def squeeze(rows):
            for index, row in enumerate(rows):
                row.update(at_ms=998 * index, done_ms=998 * index)

        cases = {
            "时间全为 0": {"edit": each(at_ms=0, done_ms=0)}, "已用加空闲超过总量": {"edit": one(3, used_mib=7000, free_mib=7000)},
            "总量中途改变": {"edit": one(9, total_mib=9000)}, "预约只剩 1 秒": {"slot": {"end": "2027-01-14T02:00:01Z"}},
            "总量全部改变": {"edit": each(total_mib=9000)}, "超出取整误差": {"edit": one(0, used_mib=500, free_mib=7691)},
            "间隔偏短": {"edit": squeeze}, "读取重叠": {"edit": one(4, done_ms=5001)}, "结束早于开始": {"edit": one(4, done_ms=3999)},
            "缺完成时间": {"edit": lambda rows: rows[0].pop("done_ms")}, "数值过大": {"edit": one(29, done_ms=10**30)},
            "差 1 秒覆盖": {"slot": {"end": "2027-01-14T02:00:30Z"}}, "早于预约": {"slot": {"start": "2027-01-14T02:00:01Z"}},
            "他人设备": {"slot": {"device": "NVIDIA GeForce RTX 4090"}}, "设备为空": {"slot": {"device": ""}},
            "他人操作": {"slot": {"operator": "B"}}, "他环境": {"slot": {"env_ref": "env:" + "c" * 64}},
        }
        for name, change in cases.items():
            with self.subTest(name):
                self.assertTrue(pm.verify(idle_record(**change)))
        allowed = {
            "驱动预留 230 MiB": {"edit": each(used_mib=500, free_mib=7458)}, "取整误差": {"edit": one(0, used_mib=500, free_mib=7690)},
            "刚好覆盖": {"slot": {"end": "2027-01-14T02:00:31Z"}}, "环境相同": {"slot": {"env_ref": BOUND["env_ref"]}},
        }
        for name, change in allowed.items():
            with self.subTest(name):
                record = idle_record(**change)
                self.assertEqual((pm.verify(record), record["conclusion"]), ([], "ready"))

    def test_rebuilt_rehearsal_order(self):
        facts = rehearsal_facts()
        facts["idle_after"] = copy.deepcopy(facts["idle"])
        self.assertTrue(pm.verify(pm.build("rehearsal", facts, NOW)))


class GateTest(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.top = Path(holder.name).resolve()

    def row(self, start=-60, end=60, **change):
        zone = timezone(timedelta(hours=8))
        times = [(NOW + timedelta(minutes=m)).astimezone(zone).isoformat() for m in (start, end)]
        return {"设备": pm.DEVICE, "操作人": "A", "环境摘要": "", "工作包": "PM", "开始时间含时区": times[0], "结束时间含时区": times[1], "独占": "是", "状态": "已预约", **change}

    def test_reservation(self):
        env = BOUND["env_ref"]
        self.assertEqual(pm.slot([self.row()], NOW, 60, env), SLOT)
        self.assertEqual(pm.slot([self.row(环境摘要=env)], NOW, 60, env), {**SLOT, "env_ref": env})
        self.assertTrue(pm.slot([self.row(), self.row(工作包="PI", 状态="已取消")], NOW, 60, env))
        bad = {"空表": [], "已过": [self.row(-60, -1)], "未到": [self.row(1, 60)], "不够长": [self.row(-60, 0.5)],
               "他包": [self.row(工作包="PI")], "非独占": [self.row(独占="否")], "未确认": [self.row(状态="待定")],
               "重叠": [self.row(), self.row(工作包="PI")], "无时区": [self.row(开始时间含时区="2027-01-14T01:00:00")],
               "无设备": [self.row(设备="")], "他设备": [self.row(设备="NVIDIA GeForce RTX 4090")], "无操作人": [self.row(操作人="")],
               "他人": [self.row(操作人="B")], "他环境": [self.row(环境摘要="env:" + "c" * 64)]}
        for name, rows in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                pm.slot(rows, NOW, 60, env)
        for name in ("设备", "操作人", "环境摘要"):  # 缺列也不放行
            row = self.row()
            del row[name]
            with self.subTest(name), self.assertRaises(KeyError):
                pm.slot([row], NOW, 60, env)

    def test_collection_stops_before_reservation_ends(self):
        """预约快结束时停止采样，进行中的读取也按剩余时间限时。样本不足只能记为数据不全。"""
        limits = []

        def slow(timeout):
            limits.append(timeout)
            time.sleep(min(timeout, 0.3))
            return {k: v for k, v in sample(0).items() if k in pm.READINGS}

        with mock.patch.dict(pm.PLANS["idle"], interval_ms=200), mock.patch.object(pm, "read_gpu", side_effect=slow):
            now = datetime.now(timezone.utc)
            slot = {**SLOT, "start": (now - timedelta(minutes=1)).strftime(pm.UTC), "end": (now + timedelta(seconds=4)).strftime(pm.UTC)}
            record = pm.record_idle(BOUND, slot)
            self.assertLess(datetime.now(timezone.utc).strftime(pm.UTC), slot["end"])
            self.assertEqual((pm.verify(record), record["conclusion"]), ([], "incomplete"))
        self.assertTrue(0 < len(limits) < 30)
        self.assertTrue(all(0 < value <= 2 for value in limits))
        self.assertEqual(limits, sorted(limits, reverse=True))

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pm.main([str(a) for a in args])
        return code, out.getvalue() + err.getvalue()

    def test_idle_command(self):
        """自造的 PE、PW 回执和预约齐全时才采样。缺一项都不得调用 nvidia-smi。"""
        pe_path, pw_path, table = self.top / "pe.json", self.top / "pw.json", self.top / "slots.csv"
        env = pe.build_receipt(windows_facts(), "windows-gpu")
        pe_path.write_text(json.dumps(env), encoding="utf-8")
        rows = pw.weights.files()
        facts = {"files": [{"state": "read", "bytes": r["bytes"], "sha256": r["sha256"] or "0" * 64,
                            "git_blob": None if r["sha256"] else r["blob"]} for r in rows], "unexpected_count": 0, "free_mib": 1}
        files, conclusion = pw.evaluate(rows, facts)
        good = {"receipt_version": pw.RECEIPT_VERSION, "created_at": "2027-01-14T00:00:00Z", "env_ref": env["env_ref"],
                "sources": pw.source_digests(), "conclusion": conclusion, "files": files, "facts": facts}
        header = pm.RESERVATIONS.read_text(encoding="utf-8-sig").splitlines()[0]
        now = datetime.now(timezone.utc)
        times = [(now + timedelta(hours=h)).isoformat() for h in (-1, 1)]
        line = f"{pm.DEVICE},PM,A,{times[0]},{times[1]},是,{env['env_ref']},,已预约,"
        self.assertEqual(len(line.split(",")), len(header.split(",")))
        args = ("idle", "--pe", pe_path, "--pw", pw_path, "--reservations", table, "--out")
        with mock.patch.object(pm, "read_gpu", side_effect=lambda timeout: {k: v for k, v in sample(0).items() if k in pm.READINGS}) as gpu, \
                mock.patch.dict(pm.PLANS["idle"], interval_ms=1):
            for name, receipt, lines in (("无预约", good, [header]), ("无设备", good, [header, line.removeprefix(pm.DEVICE)]),
                                         ("PW 未过", {**good, "conclusion": "fail"}, [header, line]),
                                         ("环境不同", {**good, "env_ref": BOUND["env_ref"]}, [header, line])):
                with self.subTest(name):
                    pw_path.write_text(json.dumps(receipt), encoding="utf-8")
                    table.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    self.assertEqual(self.run_main(*args, self.top / "x.json")[0], 2)
            gpu.assert_not_called()
            pw_path.write_text(json.dumps(good), encoding="utf-8")
            code, text = self.run_main(*args, self.top / "idle.json")
            self.assertEqual((code, gpu.call_count), (0, 30), text)
            self.assertIn("不代表 PM 通过", text)
            self.assertEqual(self.run_main("verify", self.top / "idle.json", "--pe", pe_path, "--pw", pw_path)[0], 0)
            self.assertEqual(self.run_main(*args, self.top / "idle.json")[0], 2)  # 不覆盖

    def test_never_writes_into_sources(self):
        """在没有 .git 的源码副本里运行。即使检查失效，也只会写进临时副本，不会污染真正的源码。"""
        copy_root = self.top / "archive"
        for name in ("packages/A/GPU", "packages/B/PE", "packages/B/PM", "packages/B/PW", "packages/B/EXP/worker.py"):
            source, target = pm.ROOT / name, copy_root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if source.is_dir():
                shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(source, target)
        (copy_root / "empty").mkdir()
        other = self.top / "other"
        (other / ".git").mkdir(parents=True)
        self.assertFalse(any((parent / ".git").exists() for parent in (copy_root, *copy_root.parents)))

        def files():
            return sorted(path for path in self.top.rglob("*") if path.is_file())

        def run(*args):
            done = subprocess.run([sys.executable, "-B", "-m", "packages.B.PM.baseline", *map(str, args)], cwd=copy_root,
                                  env=pe.probe_environment(), capture_output=True, timeout=60)
            return done.returncode, done.stderr.decode("utf-8")

        before = files()
        for out, reason in ((copy_root / "x.json", "源码目录"), (copy_root / "empty" / "x.json", "源码目录"),
                            (copy_root / "empty" / ".." / "x.json", "源码目录"), (other / "x.json", "仓库之外")):
            for command in (("rehearse",), ("idle", "--pe", "none.json", "--pw", "none.json")):
                with self.subTest(out=out.relative_to(self.top), command=command[0]):
                    code, text = run(*command, "--out", out)
                    self.assertEqual((code, reason in text), (2, True), text)
                    self.assertEqual(files(), before)
        # 同一副本写到外面仍可用，说明上面的拒绝不是因为副本不完整
        self.assertEqual(run("rehearse", "--out", self.top / "x.json"), (0, ""))
        self.assertEqual(run("rehearse", "--out", self.top / "x.json")[0], 2)  # 不覆盖

    def test_read_gpu(self):
        for reply, used in (((0, "500, 7600, 8188, 3\n"), 500), ((0, "500, [N/A], 8188, 3\n"), None), ((None, ""), None), ((9, "x"), None)):
            with mock.patch.object(pe, "run", return_value=reply) as called:
                self.assertEqual(pm.read_gpu()["used_mib"], used)
        self.assertNotRegex(" ".join(called.call_args.args[0]), "uuid|serial|process|apps")


if __name__ == "__main__":
    unittest.main()

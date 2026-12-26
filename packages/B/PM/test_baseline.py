"""只用自造数据，不接触 GPU，不加载模型。从仓库根目录运行：python -B -m unittest packages.B.PM.test_baseline"""
import contextlib
import copy
import io
import json
import tempfile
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
SLOT = {"start": "2027-01-14T01:00:00Z", "end": "2027-01-14T03:00:00Z"}


def sample(at, used=500, run=None, stage=None, busy=0):
    return {"at_ms": at, "run": run, "stage": stage, "used_mib": used, "free_mib": 8188 - used, "total_mib": 8188,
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
    idle = [sample(100 * k) for k in range(5)]
    return {"reservation": None, "idle": idle, "runs": runs, "samples": samples, "idle_after": copy.deepcopy(idle)}


def idle_record(**change):
    idle = [sample(1000 * k, **change) for k in range(30)]
    return pm.build("idle", {"reservation": SLOT, "idle": idle, "runs": [], "samples": [], "idle_after": []}, NOW, BOUND)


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
                 ("blank_output", "blank_output", True), ("crash", "crash", True), ("exit", "crash", False), ("hang", "hang", False)]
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
            for item in facts["samples"][10:]:
                item["at_ms"] += pm.MAX_GAP_MS

        for name, change in {"采样中断": gap, "没有采样": lambda f: f["samples"].clear(), "缺热复验": lambda f: f["runs"].pop(),
                             "少一步": lambda f: f["runs"][0]["step_us"].pop(), "缺收尾": lambda f: f["idle_after"].pop(),
                             "空载不足": lambda f: f["idle"].pop()}.items():
            with self.subTest(name):
                facts = rehearsal_facts()
                change(facts)
                self.assertEqual(self.judge(facts)[2], "incomplete")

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
            "部分读数为空": put("facts", "idle", 0, "used_mib", None), "时间倒退": put("facts", "samples", 0, "at_ms", 10**9),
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


class GateTest(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.top = Path(holder.name).resolve()

    def row(self, start=-60, end=60, **change):
        zone = timezone(timedelta(hours=8))
        times = [(NOW + timedelta(minutes=m)).astimezone(zone).isoformat() for m in (start, end)]
        return {"工作包": "PM", "开始时间含时区": times[0], "结束时间含时区": times[1], "独占": "是", "状态": "已预约", **change}

    def test_reservation(self):
        self.assertEqual(pm.slot([self.row()], NOW, 60), {"start": "2027-01-14T01:00:00Z", "end": "2027-01-14T03:00:00Z"})
        self.assertTrue(pm.slot([self.row(), self.row(工作包="PI", 状态="已取消")], NOW, 60))
        bad = {"空表": [], "已过": [self.row(-60, -1)], "未到": [self.row(1, 60)], "不够长": [self.row(-60, 0.5)],
               "他包": [self.row(工作包="PI")], "非独占": [self.row(独占="否")], "未确认": [self.row(状态="待定")],
               "重叠": [self.row(), self.row(工作包="PI")], "无时区": [self.row(开始时间含时区="2027-01-14T01:00:00")]}
        for name, rows in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                pm.slot(rows, NOW, 60)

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
        line = f"RTX 4060,PM,OP-001,{times[0]},{times[1]},是,,,已预约,"
        self.assertEqual(len(line.split(",")), len(header.split(",")))
        args = ("idle", "--pe", pe_path, "--pw", pw_path, "--reservations", table, "--out")
        with mock.patch.object(pm, "read_gpu", side_effect=lambda: {k: v for k, v in sample(0).items() if k in pm.READINGS}) as gpu, \
                mock.patch.dict(pm.PLANS["idle"], interval_ms=1):
            for name, receipt, lines in (("无预约", good, [header]), ("PW 未过", {**good, "conclusion": "fail"}, [header, line]),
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
            self.assertEqual(self.run_main(*args, pm.ROOT / "idle.json")[0], 2)  # 不写入仓库

    def test_read_gpu(self):
        for reply, used in (((0, "500, 7600, 8188, 3\n"), 500), ((0, "500, [N/A], 8188, 3\n"), None), ((None, ""), None), ((9, "x"), None)):
            with mock.patch.object(pe, "run", return_value=reply) as called:
                self.assertEqual(pm.read_gpu()["used_mib"], used)
        self.assertNotRegex(" ".join(called.call_args.args[0]), "uuid|serial|process|apps")


if __name__ == "__main__":
    unittest.main()

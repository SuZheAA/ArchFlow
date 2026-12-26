"""只用自造数据，不加载模型，不接触 GPU。从仓库根目录运行：python -B -m unittest packages.B.PM.test_s0"""
import contextlib
import copy
import importlib.util
import io
import json
import re
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from packages.B.PE import env_fingerprint as pe
from packages.B.PM import baseline as pm, s0, s0_worker
from packages.B.PM.worker import RUNS, STAGES, STEPS, Blank, Condition, Numeric
from packages.B.PW import check_weights as pw, test_check_weights as pw_test

FULL = None
LIBRARIES = ("torch", "diffusers")
LOADED = set()  # 本模块开始前已在进程里的推理库。整仓测试时可能由别的包载入


def setUpModule():
    LOADED.update(set(LIBRARIES) & set(sys.modules))


def tearDownModule():
    fresh = set(LIBRARIES) & set(sys.modules) - LOADED
    if fresh:
        raise AssertionError(f"测试父进程载入了推理库：{sorted(fresh)}")


def full():
    """完整演练只跑一次，各测试改动自己的副本。"""
    global FULL
    FULL = FULL or s0.rehearse()
    return copy.deepcopy(FULL)


def statuses(record):
    return {item["id"]: item["status"] for item in record["checks"]}


class PlanTest(unittest.TestCase):
    def test_config_follows_px(self):
        """参数取自服务器首轮的配置文件，并逐项符合 PX。"""
        config = s0.config()
        want = {"size": 512, "seed": 42, "steps": 20, "strength": 0.6, "guidance": 5, "dtype": "float16", "batch": 1,
                "offload": "S0", "tiles": [512, 64], "scheduler": "EulerDiscreteScheduler"}
        self.assertEqual({key: config[key] for key in want}, want)
        self.assertEqual(int(config["steps"] * config["strength"]), STEPS)
        sample = json.loads((s0_worker.INPUT.parent / "sample.json").read_text(encoding="utf-8"))
        self.assertIn(s0.plan()["input_sha256"], json.dumps(sample))

    def test_plan_changes_with_code(self):
        before = s0.plan()["plan_id"]
        with mock.patch.object(pe, "text_sha256", return_value="0" * 64):
            self.assertNotEqual(s0.plan()["plan_id"], before)

    def test_cap(self):
        rows = [{"free_mib": value} for value in (5000, 4000, 4500)]
        self.assertEqual(s0.cap(rows, 3), 4000 - s0.HEADROOM_MIB)
        self.assertEqual(s0.cap([{"free_mib": 100}], 1), 0)
        self.assertIsNone(s0.cap(rows, 4))
        self.assertIsNone(s0.cap([*rows, {"free_mib": None}], 4))


class RehearsalTest(unittest.TestCase):
    def check(self, record, conclusion):
        self.assertEqual(s0.verify(record), [])
        self.assertEqual(record["conclusion"], conclusion)
        self.assertNotIn("someone", json.dumps(record))
        return statuses(record)

    def test_complete(self):
        record = full()
        self.assertEqual(set(self.check(record, "rehearsal_ok").values()), {"pass"})
        self.assertTrue(record["synthetic"])
        self.assertEqual(record["facts"]["cap_mib"], 7458 - s0.HEADROOM_MIB)
        self.assertEqual([stage["status"] for run in record["facts"]["runs"] for stage in run["stages"]], ["done"] * 14)

    def test_failures(self):
        for fault, kind in (("sync_oom", "cuda_oom"), ("cuda_oom", "cuda_oom"), ("numeric", "numeric"), ("exit", "crash")):
            with self.subTest(fault):
                record = s0.rehearse({"kind": fault, "run": "cold", "stage": "load"})
                self.assertEqual(self.check(record, "fail")["stages"], "fail")
                self.assertEqual(record["facts"]["runs"][-1]["failure"], {"kind": kind, "stage": "load"})
                self.assertIn("latent", record["facts"]["evidence"][0]["digests"])  # 失败前的证据仍在

    def test_wrong_input_fails_in_its_own_stage(self):
        """输入与计划不符时，记为 preprocess 阶段的 condition，已完成的一轮仍保留，记录可复算。"""
        for run, count in (("cold", 1), ("warm", 2)):
            with self.subTest(run):
                record = s0.rehearse({"kind": "input", "run": run, "stage": "preprocess"})
                self.check(record, "fail")
                self.assertEqual(len(record["facts"]["runs"]), count)
                self.assertEqual(record["facts"]["runs"][-1]["failure"], {"kind": "condition", "stage": "preprocess"})
                self.assertNotIn("input", record["facts"]["evidence"][-1]["digests"])

    def test_wrong_results(self):
        for fault, stage, failed in (("drift", "denoise", "repeatable"), ("effective", "save", "effective"), ("slow", "denoise", "no_spill")):
            with self.subTest(fault):
                record = s0.rehearse({"kind": fault, "run": "warm", "stage": stage})
                states = self.check(record, "fail")
                self.assertEqual([name for name, state in states.items() if state == "fail"], [failed])

    def test_blocked_reading_is_incomplete(self):
        """收尾时读数卡住一次：各阶段极短且都完成，但时间线有空白，所以数据不全。"""
        count, take = 0, pm.Sampler.take

        def slow(sampler):
            nonlocal count
            if seen and count == 0:  # 子进程结束后的第一次读取
                count = 1
                time.sleep(1.5)
            return take(sampler)

        seen, execute = [], pm.execute

        def marked(*args):
            runs = execute(*args)
            seen.append(True)
            return runs

        with mock.patch.object(pm.Sampler, "take", slow), mock.patch.object(pm, "execute", marked), mock.patch.object(pm, "MAX_GAP_MS", 1000):
            record = s0.rehearse()
            self.assertEqual(count, 1)
            self.assertEqual(self.check(record, "incomplete"), {**statuses(record), "stages": "pass", "sampling": "not_run"})

    def test_deadline(self):
        """预约将尽时终止子进程，并留出收尾采样的时间。"""
        record = s0.rehearse({"kind": "hang", "run": "cold", "stage": "text"}, budget_s=4, reserve_s=2)
        self.check(record, "fail")
        self.assertEqual(record["facts"]["runs"][0]["failure"], {"kind": "deadline", "stage": "text"})
        self.assertEqual(len(record["facts"]["idle_after"]), 5)

    def test_child_never_starts_when_idle_is_unfit(self):
        for used, failed in ((6377, "idle_free"), (7958 - 3103 - s0.HEADROOM_MIB + 1, "cap")):
            with self.subTest(used), mock.patch.object(pm.subprocess, "Popen") as popen:
                record = s0.rehearse(used_mib=used)
                popen.assert_not_called()
                self.assertEqual(self.check(record, "fail")[failed], "fail")
                self.assertEqual(record["facts"]["runs"], [])


class VerifyTest(unittest.TestCase):
    def rebuild(self, edit):
        """改动事实后重建汇总和结论。"""
        record = full()
        edit(record["facts"])
        return s0.build("s0-rehearsal", record["facts"], datetime.now(timezone.utc), {"env_ref": None, "pw_sha256": None})

    def test_contradictory_facts(self):
        """须按结构问题拒绝，而不只是汇总对不上，否则重建汇总就能绕过。"""
        cases = {
            "放宽上限": lambda f: f.update(cap_mib=8000), "去掉上限": lambda f: f.update(cap_mib=None),
            "空载不足却运行": lambda f: ([row.update(used_mib=6377, free_mib=1581) for row in f["idle"]], f.update(cap_mib=1069)),
            "少一份证据": lambda f: f["evidence"].pop(), "证据错位": lambda f: f["evidence"].reverse(),
            "未知摘要": lambda f: f["evidence"][0]["digests"].update(extra="0" * 64),
            "摘要格式": lambda f: f["evidence"][0]["digests"].update(latent="x"),
            "负加载耗时": lambda f: f["evidence"][0]["load_us"].update(unet=-1),
            "加载大于阶段": lambda f: f["evidence"][0]["load_us"].update(unet=10**9),
            "绑定权重": lambda f: f.update(weights={}), "时间全为 0": lambda f: [r.update(at_ms=0, done_ms=0) for r in f["idle"]],
        }
        for name, edit in cases.items():
            with self.subTest(name):
                record = full()
                edit(record["facts"])
                problems = s0.verify(record)
                self.assertTrue(problems and problems[0].startswith("记录结构无效"), problems)

    def test_missing_evidence_is_not_a_pass(self):
        record = self.rebuild(lambda f: f["evidence"][1]["digests"].pop("noise"))
        self.assertEqual((s0.verify(record), record["conclusion"]), ([], "incomplete"))

    def test_over_cap_fails(self):
        def edit(facts):
            facts["runs"][0]["stages"][4]["reserved"] = facts["cap_mib"] * pe.MIB + extra

        for extra, state, conclusion in ((0, "pass", "rehearsal_ok"), (1, "fail", "fail")):  # 恰好等于上限可以，多 1 字节不行
            with self.subTest(extra):
                record = self.rebuild(edit)
                self.assertEqual((s0.verify(record), record["conclusion"], statuses(record)["within_cap"]), ([], conclusion, state))

    def test_least_allocated(self):
        """下限按清单手算：编码器 2 为 1,389,382,176，VAE 为 167,335,342 的两倍，主干为 5,135,149,760 的八分之一，各留 1%。"""
        least = s0.least_allocated()
        self.assertEqual(least, {"text": 1375488354, "encode": 331323977, "denoise": 635474782, "decode": 331323977})
        for name, value in least.items():
            for allocated, state in ((value, "pass"), (value - 1, "fail")):
                with self.subTest(name=name, state=state):
                    record = self.rebuild(lambda f: f["runs"][1]["stages"][STAGES.index(name)].update(allocated=allocated))
                    self.assertEqual((s0.verify(record), statuses(record)["gpu_peaks"]), ([], state))

    def test_relabel_and_every_field(self):
        base = full()
        for change in ({"synthetic": False}, {"kind": "s0-measure"}, {"synthetic": False, "kind": "s0-measure"}, {"conclusion": "measured"},
                       {"plan_id": "pms0:" + "0" * 64}, {"env_ref": "env:" + "a" * 64}, {"kind": []}):
            with self.subTest(change):
                self.assertTrue(s0.verify({**base, **change}))
        for holder in (base, base["facts"], base["facts"]["evidence"][0], base["facts"]["runs"][0]):
            for key in list(holder):
                with self.subTest(key):
                    value = holder.pop(key)
                    self.assertTrue(s0.verify(base))
                    holder[key] = value
        self.assertEqual(s0.verify(base), [])
        for value in (None, [], 1):
            self.assertTrue(s0.verify(value))


class DurationTest(unittest.TestCase):
    """手写时间线，边界可以手算。间隔 1 秒，每次读取 100 毫秒。"""

    def facts(self, spent, labels, after=True):
        def row(at, stage=None):
            return {"at_ms": at, "done_ms": at + 100, "run": stage and "cold", "stage": stage}

        stages = [{"name": name, "us": value if value is None else value * 1000} for name, value in spent.items()]
        return {"idle": [row(0)], "runs": [{"run": "cold", "stages": stages}],
                "samples": [row(1000 * k, name) for k, name in enumerate(labels, 1)],
                "idle_after": [row(1000 * (len(labels) + 1))] if after else []}

    def accepts(self, facts):
        try:
            s0.check_durations(facts, 1000)
            return True
        except pm.Malformed:
            return False

    def test_sampled_stage(self):
        """text 采到 2000 和 3000 两次：前一次采样从 1000 开始，后一次到 4100 结束，所以在 100 到 4100 毫秒之间。"""
        labels = ["preprocess", "text", "text", "encode", "encode"]
        for value, expected in ((4100, False), (3900, True), (3901, False), (100, True), (99, False), (7_200_000, False)):
            with self.subTest(value):  # 上限另受合计约束：text 夹在 1100 与 4000 之间，加 1000 偏差为 3900
                self.assertEqual(self.accepts(self.facts({"preprocess": 0, "text": value, "encode": 1100}, labels)), expected)

    def test_unsampled_stage(self):
        """没有采到的阶段最长为相邻两次采样的跨度 1100 毫秒，加上允许的偏差。"""
        labels = ["preprocess", None, "encode"]
        for value, expected in ((2100, True), (2101, False)):
            with self.subTest(value):
                self.assertEqual(self.accepts(self.facts({"preprocess": 0, "text": value, "encode": 0}, labels)), expected)

    def test_total_and_order(self):
        spent = {"preprocess": 1500, "text": 1500, "encode": 1500}
        self.assertTrue(self.accepts(self.facts(spent, [None] * 3)))  # 100 到 4000，加偏差为 4900
        self.assertFalse(self.accepts(self.facts({**spent, "load": 1500}, [None] * 3)))
        self.assertFalse(self.accepts(self.facts(spent, ["text", "preprocess"])))
        self.assertFalse(self.accepts(self.facts(spent, ["decode"])))

    def test_unfinished_stage_and_missing_tail(self):
        """被终止的阶段没有耗时，期限用尽时也可能没有收尾采样，都属合法失败。"""
        spent = {"preprocess": 100, "text": None}
        for after in (True, False):
            self.assertTrue(self.accepts(self.facts(spent, ["preprocess", *["text"] * 20], after)))
        self.assertFalse(self.accepts(self.facts({"preprocess": 100, "text": 9000}, ["preprocess", "text", "text"], False)))


class MeasureTest(pw_test.Case):
    """真实命令的前置检查。权重是自造小文件，显卡读数是虚构的，推理子进程换成演练。"""

    def setUp(self):
        super().setUp()
        env = json.loads(self.pe.read_text(encoding="utf-8"))["env_ref"]
        self.pw = self.top / "pw.json"
        self.pw.write_text(json.dumps(pw.build_receipt(self.folder, env)), encoding="utf-8")
        self.table, self.out = self.top / "slots.csv", self.top / "out" / "pm.json"
        self.out.parent.mkdir()
        self.book()
        self.total, self.jobs, self.fault, launch = 8188, [], {}, s0.launch

        def stand_in(sampler, job, log, heartbeat_s, reserve_s):
            self.jobs.append(job)
            fake = {"kit": "fake", "fault": self.fault, "cap_mib": job["cap_mib"], "input_sha256": job["input_sha256"]}
            return launch(sampler, fake, subprocess.DEVNULL, 60, 0)

        def reading(timeout):
            return dict(zip(pm.READINGS, (500, 7458, self.total, 0)))

        for patch in (mock.patch.object(s0, "launch", stand_in), mock.patch.object(pm, "read_gpu", side_effect=reading),
                      mock.patch.dict(s0.KINDS["s0-measure"], idle_count=5, interval_ms=100)):
            started = patch.start()
            self.gpu = started if isinstance(started, mock.Mock) else getattr(self, "gpu", None)
            self.addCleanup(patch.stop)

    def book(self, hours=1, package="PM"):
        now = datetime.now(timezone.utc)
        times = [(now + timedelta(hours=h)).isoformat() for h in (-1, hours)]
        header = pm.RESERVATIONS.read_text(encoding="utf-8-sig").splitlines()[0]
        self.table.write_text(f"{header}\n{pm.DEVICE},{package},A,{times[0]},{times[1]},是,,,已预约,\n", encoding="utf-8")

    def run_main(self, command="measure", **change):
        options = {"pe": self.pe, "pw": self.pw, "folder": self.folder, "reservations": self.table}
        if command == "measure":
            options.update(out=self.out, confirm=s0.plan()["plan_id"])
        options.update(change)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = s0.main([command, *(str(part) for name, value in options.items() for part in (f"--{name}", value))])
        return code, out.getvalue() + err.getvalue()

    def test_complete(self):
        code, text = self.run_main()
        self.assertEqual(code, 0, text)
        self.assertIn("由负责人决定", text)
        record = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual((record["conclusion"], record["synthetic"]), ("measured", False))
        self.assertEqual(self.jobs, [{"kit": "s0", "folder": str(self.folder), "out": str(self.out), "cap_mib": 7458 - 512,
                                      "input_sha256": s0.plan()["input_sha256"]}])
        self.assertEqual(s0.verify(record, pm.bindings(self.pe, self.pw)), [])
        old = copy.deepcopy(record)
        old["facts"]["weights"]["created_at"] = "2026-01-01T00:00:00Z"
        self.assertTrue(s0.verify(old))
        self.assertEqual(self.run_main()[0], 2)  # 不覆盖

    def test_rebuilt_records(self):
        """改动事实后用 evaluate 重建汇总、检查项和结论。A 的反例都不得再得到成功结论。"""
        self.assertEqual(self.run_main()[0], 0)
        base = json.loads(self.out.read_text(encoding="utf-8"))
        denoise, window = STAGES.index("denoise"), base["facts"]["samples"][-1]["done_ms"] - base["facts"]["samples"][0]["at_ms"]

        def digests(*runs):
            return lambda f: [f["evidence"][index]["digests"].update(input="c" * 64) for index in runs]

        def stages(**values):
            return lambda f: [stage.update(values) for run in f["runs"] for stage in run["stages"]]

        def slow(index, us):
            return lambda f: f["runs"][0]["stages"][index].update(us=us)

        cases = {
            "冷热输入同错": digests(0, 1), "冷启动输入错": digests(0), "热复验输入错": digests(1),
            "去噪 7200 秒": slow(denoise, 7200 * 10**6), "超出采样窗 5 秒": slow(0, (window + 5000) * 1000),
            "每个阶段都超出采样窗": stages(us=(window + 5000) * 1000), "峰值全为 0": stages(allocated=0, reserved=0),
            "已分配全为 0": stages(allocated=0), "逐步耗时为 0": lambda f: f["runs"][0].update(step_us=[0] * STEPS),
            "加载耗时为 0": lambda f: f["evidence"][1]["load_us"].update(unet=0),
            "超过总期限": lambda f: [row.update(at_ms=row["at_ms"] + 2 * 10**6, done_ms=row["done_ms"] + 2 * 10**6) for row in f["idle_after"]],
        }
        created = datetime.strptime(base["created_at"], pm.UTC)
        bound = {name: base[name] for name in ("env_ref", "pw_sha256")}
        for name, edit in {"不改动": lambda f: None, **cases}.items():
            with self.subTest(name):
                facts = copy.deepcopy(base["facts"])
                edit(facts)
                record = s0.build("s0-measure", facts, created, bound)
                accepted = s0.verify(record) == [] and record["conclusion"] == "measured"
                self.assertEqual(accepted, name == "不改动")

    def test_sampling_must_be_continuous(self):
        """A 在 d69d154 上的反例：删掉大部分采样并后移收尾，让 118 秒的去噪落在空白里。缺测记录可复算，但不得成功。"""
        self.assertEqual(self.run_main()[0], 0)
        base = json.loads(self.out.read_text(encoding="utf-8"))
        created = datetime.strptime(base["created_at"], pm.UTC)
        bound = {name: base[name] for name in ("env_ref", "pw_sha256")}

        def edit(facts, keep, samples_shift, denoise_us):
            facts["samples"] = [dict(row, run=None, stage=None, at_ms=row["at_ms"] + samples_shift, done_ms=row["done_ms"] + samples_shift)
                                for row in facts["samples"][keep]]
            for row in facts["idle_after"]:
                row.update(at_ms=row["at_ms"] + 120_000, done_ms=row["done_ms"] + 120_000)
            if denoise_us:
                facts["runs"][0]["stages"][STAGES.index("denoise")]["us"] = denoise_us

        for name, change in {"只留首条": (slice(0, 1), 0, 118_000_000), "只留末条并后移": (slice(-1, None), 120_000, 118_000_000),
                             "单纯缺测": (slice(0, 1), 0, None)}.items():
            with self.subTest(name):
                facts = copy.deepcopy(base["facts"])
                edit(facts, *change)
                record = s0.build("s0-measure", facts, created, bound)
                self.assertEqual((s0.verify(record), record["conclusion"], statuses(record)["sampling"]), ([], "incomplete", "not_run"))
                facts["runs"].pop()  # 同样缺测的失败记录仍是失败，类别不丢
                facts["evidence"].pop()
                facts["runs"][0]["stages"][-1].update(status="failed", us=None, allocated=None, reserved=None)
                facts["runs"][0]["failure"] = {"kind": "crash", "stage": "save"}
                record = s0.build("s0-measure", facts, created, bound)
                self.assertEqual((s0.verify(record), record["conclusion"]), ([], "fail"))

    def test_real_failures_are_kept(self):
        """真实入口的失败记录仍可复算，阶段和类别不丢。"""
        for number, (kind, stage, failure) in enumerate((("input", "preprocess", "condition"), ("cuda_oom", "denoise", "cuda_oom"),
                                                         ("sync_oom", "decode", "cuda_oom"), ("exit", "load", "crash"))):
            with self.subTest(kind):
                self.fault = {"kind": kind, "run": "warm", "stage": stage}
                out = self.out.with_name(f"f{number}.json")
                self.assertEqual(self.run_main(out=out)[0], 1)
                record = json.loads(out.read_text(encoding="utf-8"))
                self.assertEqual((s0.verify(record), record["conclusion"], record["synthetic"]), ([], "fail", False))
                self.assertEqual(record["facts"]["runs"][1]["failure"], {"kind": failure, "stage": stage})

    def test_refusals_before_touching_the_gpu(self):
        def damage():
            path = self.folder / pw_test.UNET
            path.write_bytes(path.read_bytes()[::-1])

        source = self.top / "src"  # 代替源码目录，检查失效时也不会污染真正的源码
        source.mkdir()
        patch = mock.patch.object(pm, "ROOT", source)
        patch.start()
        self.addCleanup(patch.stop)
        cases = {"计划编号不符": (lambda: None, {"confirm": "pms0:0"}), "输出在权重目录": (lambda: None, {"out": self.folder / "x.json"}),
                 "扩展名": (lambda: None, {"out": self.out.with_suffix(".txt")}), "输出在源码副本": (lambda: None, {"out": source / "x.json"}), "预约太短": (lambda: self.book(0.5), {}), "他包预约": (lambda: self.book(1, "PI"), {}), "权重损坏": (damage, {})}
        for name, (prepare, change) in cases.items():  # 损坏权重放在最后，因为它会留下
            with self.subTest(name):
                prepare()
                self.assertEqual(self.run_main(**change)[0], 2)
                self.book()
        self.gpu.assert_not_called()
        self.assertEqual((self.jobs, [*self.out.parent.iterdir(), *source.iterdir()]), ([], []))

    def test_wrong_card_never_starts_the_model(self):
        self.total = 24564
        code, text = self.run_main()
        self.assertEqual((code, self.jobs), (2, []))
        self.assertIn("显存总量", text)

    def test_preflight_lists_everything(self):
        self.assertEqual(self.run_main("preflight")[0], 0)
        code, text = self.run_main("preflight", pw=self.top / "none.json", reservations=self.top / "none.csv", folder=self.top)
        self.assertEqual((code, text.count("未满足")), (1, 3))
        self.gpu.assert_not_called()


class OrderTest(unittest.TestCase):
    """用替身检验 S0Kit 的加载、释放顺序和调用参数。不涉及数值，也不证明能在显卡上运行。"""

    def setUp(self):
        self.log, self.told = [], []
        torch = mock.MagicMock(name="torch", __version__=pe.PROFILES["windows-gpu"]["torch"])
        torch.cuda.get_device_name.return_value = pe.PROFILES["windows-gpu"]["gpu_name"]
        torch.cuda.get_device_properties.return_value.total_memory = 8188 * pe.MIB
        torch.cuda.get_per_process_memory_fraction.side_effect = lambda: torch.cuda.set_per_process_memory_fraction.call_args.args[0]
        torch.cuda.empty_cache.side_effect = lambda: self.log.append("release")
        torch.cuda.max_memory_allocated.return_value = torch.cuda.max_memory_reserved.return_value = 1
        torch.float16, torch.float32 = "torch.float16", "torch.float32"
        self.torch = torch

        def model(label):
            cls = mock.MagicMock(name=label)

            def load(path, **options):
                self.log.append(f"{Path(path).name}:{options.get('torch_dtype', '-')}")
                if "torch_dtype" in options:
                    self.assertEqual({k: options[k] for k in ("variant", "use_safetensors", "local_files_only")},
                                     {"variant": "fp16", "use_safetensors": True, "local_files_only": True})
                made = type(label, (mock.MagicMock,), {})(name=f"{label}()", dtype=options.get("torch_dtype"), use_tiling=True)
                made.eval.return_value = made.to.return_value = made
                return made
            cls.from_pretrained.side_effect = load
            return cls

        case = self

        class Pipeline:
            _execution_device = SimpleNamespace(type="cuda")

            def __init__(self, **parts):
                case.parts = parts
                self.unet, self.scheduler, self.num_timesteps, self.guidance_scale = parts["unet"], parts["scheduler"], STEPS, 5
                self.scheduler.num_inference_steps = 20

            def set_progress_bar_config(self, **_options):
                pass

            def __call__(self, **options):
                case.log.append("denoise")
                case.call = options
                self.scheduler.add_noise("latents", "noise", "timesteps")
                for index in range(STEPS):
                    options["callback_on_step_end"](self, index, 0, {"latents": "x"})
                return mock.MagicMock()

        names = ("AutoencoderKL", "EulerDiscreteScheduler", "UNet2DConditionModel")
        diffusers = SimpleNamespace(**{name: model(name) for name in names}, StableDiffusionXLImg2ImgPipeline=Pipeline)
        transformers = SimpleNamespace(**{name: model(name) for name in ("CLIPTextModel", "CLIPTextModelWithProjection", "CLIPTokenizer")})
        server = SimpleNamespace(tensor_sha=lambda value: "a" * 64, scheduler_identity=lambda value: "b" * 64,
                                 ENCODING={"original_size": [512, 512], "target_size": [512, 512], "crop": [0, 0]})
        patch = mock.patch.dict("sys.modules", {"torch": torch, "numpy": mock.MagicMock(), "diffusers": diffusers, "PIL": mock.MagicMock(),
                                                "transformers": transformers, "packages.A.GPU.run": server})
        patch.start()
        self.addCleanup(patch.stop)
        self.kit = s0_worker.S0Kit({"folder": "/w", "out": "/o/pm.json", "cap_mib": 4000, "input_sha256": s0.plan()["input_sha256"]}, self.tell)
        self.kit.pixels = None

    def tell(self, kind, /, **body):
        self.told.append((kind, body))

    def test_one_model_group_at_a_time(self):
        for name in ("preprocess", "text", "encode", "load", "denoise"):
            getattr(self.kit, name)("cold")
        self.assertEqual(self.log, [
            "tokenizer:-", "text_encoder:torch.float16", "release", "tokenizer_2:-", "text_encoder_2:torch.float16", "release",
            "vae:torch.float32", "release", "unet:torch.float16", "scheduler:-", "denoise", "release"])
        self.assertIsNone(self.kit.pipe)
        self.parts["unet"].to.assert_not_called()  # 整个主干不得搬进显存
        options = self.parts["unet"].enable_group_offload.call_args.kwargs
        self.assertEqual({k: options[k] for k in ("offload_type", "num_blocks_per_group", "use_stream")},
                         {"offload_type": "block_level", "num_blocks_per_group": 1, "use_stream": False})
        self.torch.device.assert_any_call("meta")
        call = self.call
        self.assertEqual((call["num_inference_steps"], call["strength"], call["guidance_scale"], call["output_type"]), (20, 0.6, 5, "latent"))
        self.torch.Generator.assert_called_with(device="cpu")
        self.torch.Generator.return_value.manual_seed.assert_called_with(42)
        self.assertEqual(sum(kind == "step" for kind, _ in self.told), STEPS)
        self.assertEqual({body["name"] for kind, body in self.told if kind == "digest"}, set(s0_worker.DIGESTS) - {"output"})
        self.assertEqual({k: v for k, v in self.kit.effective.items()}, {k: v for k, v in s0_worker.expected_effective(
            s0.config(), 4000).items() if k in self.kit.effective})

    def test_decode_tiles_and_blank(self):
        self.kit.latent = mock.MagicMock()
        with mock.patch.object(self.kit, "load_vae", wraps=self.kit.load_vae) as load:
            with contextlib.suppress(TypeError, Blank):  # 替身数组不能算标准差
                self.kit.decode("cold")
        load.assert_called_once_with("cold", "vae_decode")
        self.assertEqual(self.kit.effective["tiles"], [512, 64])
        self.assertEqual(self.log, ["vae:torch.float32", "release"])

    def test_numeric_is_reported(self):
        self.torch.isfinite.return_value.all.return_value = False
        with self.assertRaises(Numeric):
            self.kit.encode("cold")

    def test_wrong_runtime_is_refused(self):
        self.torch.cuda.get_device_name.return_value = "NVIDIA GeForce RTX 4090 D"
        with self.assertRaises(RuntimeError):
            s0_worker.S0Kit({"folder": "/w", "out": "/o/pm.json", "cap_mib": 4000, "input_sha256": "0" * 64}, self.tell)

    def test_input_is_read_once(self):
        """核验和解码须是同一份字节。第二次读取会得到别的内容。"""
        image = sys.modules["PIL"].Image
        good = s0_worker.INPUT.read_bytes()
        with mock.patch.object(s0_worker, "INPUT") as source:
            source.read_bytes.side_effect = [good, b"changed"]
            self.kit.preprocess("cold")
            self.assertEqual(source.read_bytes.call_count, 1)
            self.assertEqual(image.open.call_args.args[0].getvalue(), good)
            image.open.reset_mock()
            self.told.clear()
            with self.assertRaises(Condition):
                self.kit.preprocess("warm")
        image.open.assert_not_called()
        self.assertEqual(self.told, [])  # 不回报与计划不符的摘要

    def test_guard(self):
        s0_worker.guard("socket.connect", (None, ("127.0.0.1", 80)))
        for event, args in (("socket.connect", (None, ("192.0.2.1", 443))), ("socket.getaddrinfo", ("example.org",)), ("subprocess.Popen", ())):
            with self.subTest(event), self.assertRaises(PermissionError):
                s0_worker.guard(event, args)


def interface_command(name):
    return [sys.executable, "-B", "-X", "faulthandler", "-m", "unittest", f"packages.B.PM.s0_interface.InterfaceChecks.{name}"]


class InterfaceTest(unittest.TestCase):
    """两项接口核对各用一个子进程，父进程不载入推理库。缺库才跳过，出错、崩溃、漏跑和超时都算失败。"""
    timeout_s = 300

    def isolated(self, name):
        missing = [library for library in LIBRARIES if importlib.util.find_spec(library) is None]
        if missing:
            self.skipTest(f"没有推理库：{'、'.join(missing)}")
        environment = {**pe.probe_environment(), "CUDA_VISIBLE_DEVICES": "-1"}
        try:
            child = subprocess.run(interface_command(name), cwd=pm.ROOT, env=environment, stdin=subprocess.DEVNULL, capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=self.timeout_s)
        except subprocess.TimeoutExpired:
            self.fail(f"{name} 超过 {self.timeout_s} 秒，已终止")
        # 只看退出码不够：Python 3.11 一项都没跑也返回 0
        if child.returncode or not re.search(r"^Ran 1 test in \S+\n\nOK$", child.stderr, re.M):
            self.fail(f"{name} 未通过，退出码 {child.returncode}\n{child.stderr[-4000:]}")

    def test_signatures(self):
        self.isolated("test_signatures")

    def test_pipeline_accepts_config_only_vae(self):
        self.isolated("test_pipeline_accepts_config_only_vae")


class IsolationTest(unittest.TestCase):
    """隔离本身的规则。用自造子进程，不需要推理库。"""

    def outcome(self, code, found=True, timeout_s=60):
        result, case = unittest.TestResult(), InterfaceTest("test_signatures")
        case.timeout_s = timeout_s
        with mock.patch.object(importlib.util, "find_spec", side_effect=lambda name: object() if found is True or name in found else None), \
                mock.patch(f"{__name__}.interface_command", return_value=[sys.executable, "-B", "-c", code]) as command:
            case.run(result)
        self.assertEqual(result.testsRun, 1)
        return {"skipped": len(result.skipped), "failed": len(result.failures) + len(result.errors), "started": command.call_count}

    @staticmethod
    def child(body):
        return f"import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        {body}\nunittest.main()"

    def test_only_a_missing_library_skips(self):
        for found in ((), ("torch",), ("diffusers",)):
            with self.subTest(found=found):
                self.assertEqual(self.outcome("", found), {"skipped": 1, "failed": 0, "started": 0})
        self.assertEqual(self.outcome(self.child("pass")), {"skipped": 0, "failed": 0, "started": 1})

    def test_everything_else_fails(self):
        cases = {
            "断言不符": self.child("self.fail()"),
            "库已安装但导入失败": self.child("raise ImportError('broken')"),
            "子进程自行跳过": self.child("self.skipTest('no')"),
            "一项都没跑": "import unittest; unittest.main(argv=['x'], exit=False)",
            "没有任何输出": "",
            "中途崩溃": "import os; os._exit(139)",
            "通过后在退出时崩溃": self.child("pass").replace("unittest.main()", "unittest.main(exit=False)\nimport os; os._exit(3)"),
        }
        for name, code in cases.items():
            with self.subTest(name):
                self.assertEqual(self.outcome(code), {"skipped": 0, "failed": 1, "started": 1})
        with self.subTest("超时"):
            self.assertEqual(self.outcome("import time; time.sleep(60)", timeout_s=1), {"skipped": 0, "failed": 1, "started": 1})

    def test_parent_modules_do_not_import_inference_libraries(self):
        """在全新进程里载入两份测试和全部 PM 模块。运行期间的情况由 tearDownModule 核对。"""
        code = ("import sys\nfrom packages.B.PM import baseline, s0, s0_worker, test_baseline, test_s0, worker\n"
                f"print(sorted(set({LIBRARIES!r}) & set(sys.modules)))")
        done = subprocess.run([sys.executable, "-B", "-c", code], cwd=pm.ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "[]"), done.stderr)


if __name__ == "__main__":
    unittest.main()

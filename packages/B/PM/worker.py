"""PM 子进程：按固定阶段执行，逐条回报耗时和峰值。

本版只有模拟阶段，不加载模型，不导入 torch。真实阶段接入时复用 Meter，把 device 换成 torch.cuda。
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from packages.B.EXP.worker import guard  # noqa: E402  只用标准库，不会带入模拟后端

MARK = "@PM "
RUNS = ("cold", "warm")
STAGES = ("preprocess", "text", "encode", "load", "denoise", "decode", "save")
REUSABLE = ("text", "encode", "load")  # 热复验可沿用冷启动的结果，此时不计时
STEPS = 12  # 设定 20 步、强度 0.6
KINDS = ("cuda_oom", "host_oom", "numeric", "blank_output", "crash", "hang", "deadline", "condition")


def say(kind, /, **body):
    sys.stdout.write(MARK + json.dumps({"type": kind, **body}, allow_nan=False) + "\n")
    sys.stdout.flush()


class Numeric(ValueError):
    """潜变量或输出出现 NaN 或无穷。"""


class Blank(ValueError):
    """输出为纯色或近似纯色。"""


class Condition(ValueError):
    """输入与计划不符。"""


def classify(error: BaseException) -> str:
    if type(error).__name__ == "OutOfMemoryError":  # torch.cuda.OutOfMemoryError
        return "cuda_oom"
    return {MemoryError: "host_oom", Numeric: "numeric", Blank: "blank_output",
            Condition: "condition"}.get(type(error), "crash")


class Meter:
    """分阶段计时与取峰值。device 只需四个函数，与 torch.cuda 同名。

    CUDA 调用是异步的，所以计时起止前都要同步，否则耗时会记到后面的阶段。
    """

    def __init__(self, device, tell=say, clock=time.perf_counter_ns):
        self.device, self.tell, self.clock = device, tell, clock

    def _peaks(self):
        return {"allocated": self.device.max_memory_allocated(), "reserved": self.device.max_memory_reserved()}

    @contextlib.contextmanager
    def stage(self, run, name):
        self.tell("begin", run=run, stage=name)
        start = None
        try:
            self.device.synchronize()
            self.device.reset_peak_memory_stats()
            start = self.clock()
            yield
            self.device.synchronize()
            result = {"us": (self.clock() - start) // 1000, **self._peaks()}
        except Exception as error:
            result = {"us": None, "allocated": None, "reserved": None}
            if start is not None:  # 峰值清零之前就失败时，读到的是上一阶段的峰值，不能记在这里
                result["us"] = (self.clock() - start) // 1000
                with contextlib.suppress(Exception):  # 设备已出错时，读峰值也可能失败
                    result.update(self._peaks())
            self.tell("failed", run=run, stage=name, kind=classify(error), **result)
            raise
        self.tell("end", run=run, stage=name, **result)

    def steps(self, run, count, work):
        """逐步执行并计时，每步前后都同步。"""
        for index in range(count):
            start = self.clock()
            work(index)
            self.device.synchronize()
            self.tell("step", run=run, us=(self.clock() - start) // 1000)


# ---------- 模拟 ----------

class OutOfMemoryError(RuntimeError):
    """与 torch 的类型同名，只用来检验归类。"""


class FakeDevice:
    """只记数，不分配显存。数值是虚构的。"""

    def __init__(self):
        self.now = self.peak = 0
        self.broken = False

    def synchronize(self):
        if self.broken:
            raise OutOfMemoryError("模拟 /home/someone/private")

    def reset_peak_memory_stats(self):
        self.peak = self.now

    def max_memory_allocated(self):
        return self.peak

    def max_memory_reserved(self):
        return self.peak + (64 << 20)

    def hold(self, mib):
        self.now = mib << 20
        self.peak = max(self.peak, self.now)


FAKE_MIB = {"preprocess": 0, "text": 1600, "encode": 700, "load": 100, "denoise": 3300, "decode": 1900, "save": 0}


def rehearse(fault: dict) -> None:
    device = FakeDevice()
    meter = Meter(device)
    for run in RUNS:
        for name in STAGES:
            if run == "warm" and name in REUSABLE:
                say("reused", run=run, stage=name)
                continue
            broken = fault.get("kind") if (fault.get("run"), fault.get("stage")) == (run, name) else None
            device.broken = broken == "sync_oom"
            with meter.stage(run, name):
                device.hold(FAKE_MIB[name])
                trip(broken)
                if name == "denoise":
                    meter.steps(run, STEPS, lambda index: time.sleep(0.2 if broken == "slow" and index > 1 else 0.02))
                else:
                    time.sleep(0.02)
                device.hold(0)


def trip(kind):
    if kind == "exit":
        os._exit(9)
    if kind == "hang":
        time.sleep(3600)
    error = {"cuda_oom": OutOfMemoryError, "host_oom": MemoryError, "numeric": Numeric, "blank_output": Blank,
             "crash": RuntimeError}.get(kind)
    if error:
        raise error("模拟 /home/someone/private")  # 路径不得进入记录


def main() -> int:
    job = json.loads(sys.stdin.readline())
    sys.addaudithook(guard)  # 禁止联网和启动其他程序。防误用，不是沙箱
    say("hello")
    try:
        rehearse(job["fault"])
    except Exception:  # 类别已由 Meter 回报
        return 1
    say("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""本机 CPU 输入核对进程异常退出时，停止当前服务内的后续调用。"""
import subprocess
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from time import monotonic

from packages.A.R02b.compiler import InvalidBrief


class WorkerStopped(InvalidBrief):
    def __init__(self):
        super().__init__({"/worker": "本机预处理进程异常，当前服务已停止预处理"})


class WorkerBusy(InvalidBrief):
    def __init__(self):
        super().__init__({"/queue": "本次核对已停止或等待超时"})


_WAIT_SECONDS = 30
_cancelled = ContextVar("worker_cancelled", default=None)
_lock = Lock()
_stopped = False
_checks = ContextVar("worker_rechecks", default=())


def stopped():
    """仅公开本服务是否因预处理访问冲突停用，不提供重置入口。"""
    return _stopped


@contextmanager
def recheck_before_start(check):
    """同一请求从外向内核对项目、来源和归档，嵌套调用不覆盖上层检查。"""
    token = _checks.set((*_checks.get(), check))
    try:
        yield
    finally:
        _checks.reset(token)


@contextmanager
def cancel_on(event):
    """只监听当前请求，不停止其他项目的工作。"""
    token = _cancelled.set(event)
    try:
        ensure_active()
        yield
    finally:
        _cancelled.reset(token)


def ensure_active():
    flag = _cancelled.get()
    if flag is not None and flag.is_set():
        raise WorkerBusy()


def ensure_available():
    """只核对当前请求是否被取消、预处理环境是否已停用，不取得执行锁。"""
    ensure_active()
    if stopped():
        raise WorkerStopped()


@contextmanager
def _slot():
    deadline = monotonic() + _WAIT_SECONDS
    while True:
        ensure_active()
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise WorkerBusy()
        if _lock.acquire(timeout=min(remaining, .1)):
            break
    try:
        if monotonic() >= deadline:
            raise WorkerBusy()
        ensure_active()
        yield
    finally:
        _lock.release()


def invoke(worker, python, packet):
    global _stopped
    # 原图、边缘和深度共用同一环境。并发请求等待同一把锁，进入后再检查故障。
    with _slot():
        if not _stopped:
            for check in _checks.get():
                check()
            try:
                ensure_active()
                result = worker(python, packet)
                ensure_active()
                return result
            except subprocess.CalledProcessError as exc:
                # Windows STATUS_ACCESS_VIOLATION 的无符号与有符号表示。
                if exc.returncode not in (0xC0000005, -1073741819):
                    raise
                _stopped = True
    # 离开底层异常处理后再构造可公开的错误，不传递调用命令或标准错误。
    raise WorkerStopped()

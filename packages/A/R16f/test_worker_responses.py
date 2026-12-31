"""只用合成输入与进程异常，检查队列状态和公开异常边界。"""
import subprocess

import pytest

from packages.A.R02b.compiler import InvalidBrief
from packages.A.R16f import control_inputs, paired_inputs as pair, sdxl_inputs, worker_guard
from packages.A.R16f.test_control_inputs import args
from packages.A.R16f.test_paired_inputs import item, registered, sample
from packages.A.R16f.test_sdxl_inputs import case


def assert_public(error, field):
    assert type(error) is InvalidBrief
    assert set(error.problems) == {field}
    assert "fixture-private" not in str(error)
    assert error.__context__ is None and error.__cause__ is None


@pytest.mark.parametrize("timeout", [True, False])
@pytest.mark.parametrize("control", [True, False])
def test_worker_failure_is_not_attached(case, args, monkeypatch, timeout, control):
    calls = []

    def fail(*_):
        calls.append(1)
        payload = dict(output=b"fixture-private", stderr=b"fixture-private")
        if timeout:
            raise subprocess.TimeoutExpired(["fixture-private"], 1, **payload)
        raise subprocess.CalledProcessError(1, ["fixture-private"], **payload)

    monkeypatch.setattr(sdxl_inputs, "_invoke", fail)
    operation, data, field = ((control_inputs.inspect_control, args, "/control") if control
                              else (sdxl_inputs.inspect_inputs, case, "/inputs"))
    with pytest.raises(InvalidBrief) as caught:
        operation(**data)
    assert_public(caught.value, field)
    assert calls == [1] and not worker_guard.stopped()


@pytest.mark.parametrize("busy", [True, False])
def test_condition_failure_through_pair(item, monkeypatch, busy):
    def interrupt(**kwargs):
        if busy:
            raise worker_guard.WorkerBusy()
        raise ValueError("fixture-private")

    original = control_inputs.inspect_control
    monkeypatch.setattr(control_inputs, "inspect_control", interrupt)
    with pytest.raises(InvalidBrief) as caught:
        pair.inspect_paired_inputs(**item)
    if busy:
        assert type(caught.value) is worker_guard.WorkerBusy
        assert set(caught.value.problems) == {"/queue"}
    else:
        assert_public(caught.value, "/pair")
    monkeypatch.setattr(control_inputs, "inspect_control", original)
    assert pair.inspect_paired_inputs(**item)["inference"] is False


def test_registered_call_preserves_queue_state(registered, monkeypatch):
    _, archive, _, request = registered

    def interrupt(**kwargs):
        raise worker_guard.WorkerBusy()

    monkeypatch.setattr(control_inputs, "inspect_control", interrupt)
    with pytest.raises(worker_guard.WorkerBusy):
        pair.inspect_registered_canny(archive=archive, **request)


def test_registered_failure_discards_inner_error(registered, monkeypatch):
    _, archive, _, request = registered

    def fail(**kwargs):
        raise ValueError("fixture-private")

    monkeypatch.setattr(control_inputs, "inspect_control", fail)
    with pytest.raises(InvalidBrief) as caught:
        pair.inspect_registered_canny(archive=archive, **request)
    assert_public(caught.value, "/pair")

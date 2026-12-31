"""只在内存中派生 IF 的模拟记录，不创建真实尝试、样本或费用。"""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from contracts.v1 import check
from packages.A.R01b.reconcile import reconcile


_EXAMPLE = json.loads((Path(check.__file__).parent / "examples/valid.json").read_text("utf8"))
_AT = _EXAMPLE["as_of"]


def _money(value):
    return {"currency": "USD", "amount": value}


@pytest.fixture()
def batch():
    # 正例的无条件模拟任务。添加一次失败作为前序，保留原成功记录。
    raw = deepcopy(_EXAMPLE["records"])
    rows = [raw[i] for i in (0, 2, 7, 13, 15, 18, 19, 25, 26, 27, 44, 46, 47)]
    run, asset, result, group, end = (raw[i] for i in (25, 26, 27, 46, 47))
    group.update(batch_kind="tool_comparison", env_ref=None, planned_tasks=1)
    run.update(effective_attempt_no=2, budget=dict(per_attempt=_money("0.20"),
               total=_money("0.30"), approval_ref="example-only"))
    failed = raw[28]["attempts"][0]
    failed["cost"] = _money("0.08")
    run["attempts"][0].update(attempt_no=2, cost=_money("0.12"))
    run["attempts"].insert(0, failed)
    result["attempt_no"] = asset["origin"]["attempt_no"] = 2
    start = dict(end, attempt_id=failed["attempt_id"], status="failed", output_valid=None,
                 output_sha256=None, validity_reason=None, reason="示例", failure_stage="provider",
                 currency="USD", actual_cost="0.080000")
    end.update(retry_of=failed["attempt_id"], currency="USD", actual_cost="0.12")
    rows.append(start)
    assert not check.validate(rows, _AT)
    return rows, run, start, end, group


def audit(rows):
    original = deepcopy(rows)
    report = reconcile(rows, _AT)
    assert original == rows
    assert report["stage"] == "preparation_only" and report["approval"] is False
    assert set(report) == {"stage", "approval", "issues", "if_codes", "counts"}
    return report


def test_echo_and_retry(batch):
    rows, _, _, end, _ = batch
    rows.append(dict(end, event_no=2))
    report = audit(rows)
    assert report == audit(rows[::-1])
    assert report["issues"] == report["if_codes"] == []
    assert report["counts"] == dict(mode="simulation", planned=1, runs=1, events=3, attempts=2,
                                    failed=1, succeeded=1, pending_review=0, cancelled=0,
                                    queued=0, running=0, unknown_cost=0)


@pytest.mark.parametrize("single,total,a,b,expected", [
    ("0.20", "0.30", "0.10", "0.20", set()),
    ("0.20", "0.299999", "0.10", "0.20", {"OVER_TOTAL"}),
    ("0.199999", "0.30", "0", "0.20", {"OVER_SINGLE"}),
    ("0", "0", "0", "0.000001", {"OVER_SINGLE", "OVER_TOTAL"}),
    ("999999999.999999", "999999999.999999", "999999999.999999", "0.000001", {"OVER_TOTAL"}),
    ("0", "0", "0", "0", set()),
])
def test_exact_limits_preserve_contract_decision(batch, single, total, a, b, expected):
    rows, run, start, end, _ = batch
    run["budget"].update(per_attempt=_money(single), total=_money(total))
    for attempt, event, amount in zip(run["attempts"], (start, end), (a, b)):
        attempt["cost"] = _money(amount)
        event["actual_cost"] = amount
    errors = check.validate(rows, _AT)
    result = audit(rows)
    assert result["if_codes"] == sorted({code for code, _ in errors})
    assert set(result["issues"]) == expected | ({"IF"} if errors else set())
    if errors:
        assert result["counts"] is None


@pytest.mark.parametrize("case,issue", [
    ("budget", "CURRENCY"), ("attempt", "CURRENCY"), ("event", "CURRENCY"),
    ("actual", "COST_DRIFT"), ("missing", "MISSING_EVENT"), ("duplicate", "DUP_ATTEMPT"),
    ("extra", "TASK_COUNT"), ("kind", "BATCH"), ("echo", "COST_DRIFT"),
    ("no_cost", "UNSETTLED"), ("no_budget", "NO_BUDGET"), ("mixed", "MODE"),
    ("late", "RECEIPT_REUSE"), ("gap", "MISSING_STATUS"), ("blank", "LOG_COST_MISSING"),
])
def test_discrepancies(batch, case, issue):
    rows, run, start, end, group = batch
    if case == "budget":
        run["budget"]["per_attempt"]["currency"] = "EUR"
    elif case == "attempt":
        run["attempts"][0]["cost"]["currency"] = "EUR"
    elif case == "event":
        end["currency"] = "EUR"
    elif case == "actual":
        start["actual_cost"] = "0.079999"
    elif case == "missing":
        rows.remove(start)
    elif case == "duplicate":
        run["attempts"][1]["attempt_id"] = start["attempt_id"]
    elif case == "extra":
        group["planned_tasks"] = 3
    elif case == "kind":
        group.update(batch_kind="controlled", env_ref="ENV-DEMO")
    elif case == "echo":
        rows.append(dict(end, event_no=2, actual_cost="0.13"))
    elif case == "no_cost":
        run["attempts"][1]["cost"] = None
    elif case == "no_budget":
        run["budget"] = None
    elif case == "mixed":
        end["mode"] = "diagnostic"
    elif case == "late":
        run["attempts"][0]["late_receipt_ids"] = [run["attempts"][1]["receipt_id"]]
    elif case == "gap":
        start.update(status="running", failure_stage=None, reason=None)
    elif case == "blank":
        end["actual_cost"] = None
    report = audit(rows)
    assert issue in report["issues"]
    if case == "no_cost":
        assert report["counts"]["unknown_cost"] == 1
    if case == "duplicate":
        assert report["counts"] is None


def test_cross_run_reuse(batch):
    rows, run, start, end, group = batch
    second = deepcopy(run)
    second.update(run_id="run_example0002", idempotency_key="example-two",
                  status="failed", effective_attempt_no=None)
    second["attempts"].pop()
    rows.extend([second, dict(start, run_id=second["run_id"], arm="test-b")])
    group["planned_tasks"] = 2
    report = audit(rows)
    assert "DUP_ATTEMPT" in report["issues"] and report["counts"] is None
    second["attempts"][0]["attempt_id"] = rows[-1]["attempt_id"] = "att_example0002"
    assert audit(rows)["counts"]["failed"] == 2
    second["idempotency_key"] = run["idempotency_key"]
    assert "REQUEST_REUSE" in audit(rows)["issues"]


def test_unsettled_no_retry_or_budget_release(batch):
    rows, run, start, end, _ = batch
    rows[:] = [r for r in rows if r["contract"] != "result" and
               not (r["contract"] == "asset" and r["origin"]["type"] == "run_output")]
    run.update(status="pending_review", effective_attempt_no=None)
    run["attempts"][-1].update(status="pending_review", receipt_id=None, ended_at=None, cost=None,
                               error=deepcopy(_EXAMPLE["records"][36]["attempts"][0]["error"]))
    end.update(status="pending_review", actual_cost=None, reserved_cost="0.20", output_sha256=None,
               reason="待核", failure_stage="provider", output_valid=None, validity_reason=None)
    report = audit(rows)
    assert report["issues"] == ["PENDING", "UNSETTLED"]
    assert report["counts"]["pending_review"] == report["counts"]["unknown_cost"] == 1
    end["currency"] = None
    assert "CURRENCY" in audit(rows)["issues"]


def test_missing_actual_is_not_zero(batch):
    rows, run, start, end, _ = batch
    run["attempts"][0]["cost"] = _money("0")
    start.update(actual_cost=None, reserved_cost="0")
    assert audit(rows)["issues"] == ["LOG_COST_MISSING"]


@pytest.mark.parametrize("value", [None, 1, "0.0000001", "0\n", "０", "1e-3", "-1"])
def test_no_coercion(batch, value):
    rows, run, *_ = batch
    run["budget"]["per_attempt"]["amount"] = value
    result = audit(rows)
    assert result["issues"] and result["counts"] is None


@pytest.mark.parametrize("bad", [None, {}, [], [None], [{"contract": "not-a-record"}]])
def test_malformed(bad):
    result = audit(bad)
    assert result["issues"] and result["counts"] is None


@pytest.mark.parametrize("at", [None, "", "2026-12-29", "2026-02-29T00:00:00Z"])
def test_no_implicit_clock(batch, at):
    result = reconcile(batch[0], at)
    assert result["issues"] and result["counts"] is None


@pytest.mark.parametrize("change,issue", [
    ("environment", "ENV_DRIFT"), ("blank", "ENV_MISSING"),
    ("phase", "PHASE_DRIFT"), ("validity", "OUTPUT_DISPUTE"),
    ("receipt", "BLANK_RECEIPT"), ("late", "BLANK_RECEIPT"),
])
def test_attempt_evidence_conflict(batch, change, issue):
    rows, run, _, end, _ = batch
    echo = dict(end, event_no=2)
    if change == "environment":
        echo["env_ref"] = "ENV-SECOND"
    elif change == "blank":
        echo["env_ref"] = " "
    elif change == "phase":
        end["run_phase"], echo["run_phase"] = "cold", "warm"
    elif change == "validity":
        echo.update(output_valid=False, validity_reason="复核有分歧")
    elif change == "receipt":
        run["attempts"][1]["receipt_id"] = " "
    else:
        run["attempts"][0]["late_receipt_ids"] = [" "]
    rows.append(echo)
    report = audit(rows)
    assert report == audit(rows[::-1])
    assert issue in report["issues"]
    if not report["if_codes"]:
        assert report["counts"]["attempts"] == 2
        assert report["counts"]["events"] == 3


def test_distinct_attempts_and_unknown_phase(batch):
    rows, _, start, end, _ = batch
    start.update(env_ref="ENV-OTHER", run_phase="cold")
    rows.append(dict(end, event_no=2, run_phase="warm"))
    assert end["run_phase"] == "unobserved"
    assert audit(rows)["issues"] == []


@pytest.mark.parametrize("status", ["planned", "blocked"])
@pytest.mark.parametrize("actual,reserved,currency,expected", [
    (None, None, None, []),
    (None, "0.20", "USD", []),
    ("0.000000", None, "USD", []),
    ("0.000001", None, "USD", ["UNATTRIBUTED_COST"]),
    ("1.23", "0.20", None, ["CURRENCY", "UNATTRIBUTED_COST"]),
    ("1.23", None, "EUR", ["CURRENCY", "UNATTRIBUTED_COST"]),
    ("0", None, None, ["CURRENCY"]),
    (None, "0.20", None, ["CURRENCY"]),
])
def test_unassigned_events(batch, status, actual, reserved, currency, expected):
    rows, _, start, _, _ = batch
    event = dict(start, attempt_id=None, retry_of=None, status=status, event_no=3,
                 actual_cost=actual, reserved_cost=reserved, currency=currency)
    if status == "planned":
        event.update(failure_stage=None, reason=None)
    rows.extend([event, dict(event, event_no=4)])
    report = audit(rows)
    assert report == audit(rows[::-1])
    assert not report["if_codes"]
    assert report["issues"] == expected
    assert report["counts"]["events"] == 4 and report["counts"]["attempts"] == 2


def test_unassigned_charge_cannot_settle_retry(batch):
    rows, _, start, end, _ = batch
    rows.append(dict(start, attempt_id=None, status="blocked", event_no=2,
                     actual_cost=end["actual_cost"]))
    end["actual_cost"] = None
    result = audit(rows)
    assert not result["if_codes"]
    assert result["issues"] == ["LOG_COST_MISSING", "UNATTRIBUTED_COST"]

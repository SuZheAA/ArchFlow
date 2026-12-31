"""R01b 离线对账。只读单批已解析记录，不改变 IF 裁决或释放费用预留。"""
from collections import Counter, defaultdict
import re

from contracts.v1 import check


def _units(text):
    """IF 金额至多六位小数。统一放大后按整数比较，避免舍入和环境精度干扰。"""
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?", text):
        raise ValueError("amount")
    whole, _, fraction = text.partition(".")
    return int(whole) * 1_000_000 + int(fraction.ljust(6, "0"))


def _event_amount(event, currencies, issues):
    currency = event["currency"]
    if currency is not None:
        currencies.add(currency)
    actual, reserved = event["actual_cost"], event["reserved_cost"]
    if currency is None and (actual is not None or reserved is not None):
        issues.add("CURRENCY")
    if reserved is not None:
        _units(reserved)
    return None if actual is None else _units(actual)


def _costs(run, events, issues):
    budget = run["budget"]
    currencies = set()
    if budget:
        limit, total = budget["per_attempt"], budget["total"]
        currencies.update((limit["currency"], total["currency"]))
        single, maximum = _units(limit["amount"]), _units(total["amount"])
    # planned、blocked 可无尝试号。单独查币种和实付，不能替任何一次尝试结算。
    for event in events.get(None, ()):
        if _event_amount(event, currencies, issues):
            issues.add("UNATTRIBUTED_COST")
    known = 0
    for item in run["attempts"]:
        cost = item["cost"]
        amount = None
        if cost is None:
            issues.add("UNSETTLED")
        else:
            currencies.add(cost["currency"])
            amount = _units(cost["amount"])
            if budget and cost["currency"] == total["currency"]:
                known += amount
            if not budget and amount:
                issues.add("NO_BUDGET")
            if budget and cost["currency"] == limit["currency"] and amount > single:
                issues.add("OVER_SINGLE")

        # 一次尝试的多个事件只核对，不累加。预留不能替代实际费用。
        logged = False
        for event in events[item["attempt_id"]]:
            actual = _event_amount(event, currencies, issues)
            if actual is not None:
                logged = True
                if actual != amount:
                    issues.add("COST_DRIFT")
        if amount is not None and not logged and (budget or amount):
            issues.add("LOG_COST_MISSING")
    if len(currencies) > 1 or any(not re.fullmatch("[A-Z]{3}", c) for c in currencies):
        issues.add("CURRENCY")
    if budget and known > maximum:
        issues.add("OVER_TOTAL")


def _check_events(events, issues):
    """只比较同一次尝试。未观测的冷热状态和待定意见不作为反证。"""
    environments = {e["env_ref"] for e in events if e["env_ref"] is not None}
    if any(not ref.strip() for ref in environments):
        issues.add("ENV_MISSING")
    if len({ref for ref in environments if ref.strip()}) > 1:
        issues.add("ENV_DRIFT")
    phases = {e["run_phase"] for e in events if e["run_phase"] != "unobserved"}
    if len(phases) > 1:
        issues.add("PHASE_DRIFT")
    verdicts = defaultdict(set)
    for event in events:
        if event["output_sha256"] is not None and event["output_valid"] is not None:
            verdicts[event["output_sha256"]].add(event["output_valid"])
    if any(len(values) > 1 for values in verdicts.values()):
        issues.add("OUTPUT_DISPUTE")


def _inspect(records, issues):
    groups = [r for r in records if r["contract"] == "experiment_batch"]
    if len(groups) != 1 or groups[0]["batch_kind"] != "tool_comparison":
        issues.add("BATCH")
        return None
    planned = groups[0]["planned_tasks"]
    runs = [r for r in records if r["contract"] == "run"]
    providers = {r["capability_id"]: r["provider"] for r in records if r["contract"] == "capability"}
    log = defaultdict(lambda: defaultdict(list))
    modes = set()
    events = 0
    for row in records:
        if row["contract"] == "experiment_attempt":
            log[row["run_id"]][row["attempt_id"]].append(row)
            modes.add(row["mode"])
            events += 1
    if len(modes) > 1:
        issues.add("MODE")
    if len(runs) != planned or set(log) != {r["run_id"] for r in runs}:
        issues.add("TASK_COUNT")

    seen, receipts, requests = set(), set(), set()
    counts = Counter()
    for run in runs:
        token = (run["project_id"], run["idempotency_key"])
        if token in requests:
            issues.add("REQUEST_REUSE")
        requests.add(token)
        by_id = log[run["run_id"]]
        provider = providers.get(run["request"]["capability_id"])
        _costs(run, by_id, issues)
        for item in run["attempts"]:
            key = item["attempt_id"]
            if key in seen:
                issues.add("DUP_ATTEMPT")
            seen.add(key)
            counts[item["status"]] += 1
            if item["cost"] is None:
                counts["unknown_cost"] += 1
            _check_events(by_id[key], issues)
            if not by_id[key]:
                issues.add("MISSING_EVENT")
            elif not any(e["status"] == item["status"] for e in by_id[key]):
                issues.add("MISSING_STATUS")
            for ref in [item["receipt_id"], *item["late_receipt_ids"]]:
                if ref is not None:
                    if not ref.strip():
                        issues.add("BLANK_RECEIPT")
                    if (provider, ref) in receipts:
                        issues.add("RECEIPT_REUSE")
                    receipts.add((provider, ref))
    if counts["pending_review"]:
        issues.add("PENDING")
    if issues.intersection({"IF", "TASK_COUNT", "DUP_ATTEMPT", "MODE", "REQUEST_REUSE"}):
        return None
    keys = ("queued", "running", "pending_review", "succeeded", "failed", "cancelled", "unknown_cost")
    return dict(mode=next(iter(modes), None), planned=planned, runs=len(runs), events=events, attempts=len(seen),
                **{key: counts[key] for key in keys})


def reconcile(records, as_of):
    """返回原契约错误码、补充问题和可归属的记录数。任何结果都不能授权或计入横评。"""
    issues = set()
    codes = []
    counts = None
    try:
        if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
            raise ValueError("records")
        if not re.fullmatch(check.SCHEMAS["common"]["$defs"]["utc_time"]["pattern"], as_of, re.ASCII):
            raise ValueError("time")
        check.when(as_of)
        codes = sorted({code for code, _ in check.validate(records, as_of)})
        if codes:
            issues.add("IF")
        if "SCHEMA_INVALID" not in codes:
            counts = _inspect(records, issues)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OverflowError, RecursionError):
        issues.add("INVALID")
    return dict(stage="preparation_only", approval=False, issues=sorted(issues), if_codes=codes, counts=counts)

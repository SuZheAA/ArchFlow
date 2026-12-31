"""停写副本中的任务与父版登记预检。只读数据库，不核验模板、权限或图像字节。"""
import argparse
import json
from pathlib import Path
import re
import sqlite3

from sqlalchemy.exc import SQLAlchemyError

from packages.A.R02b.compiler import clean, digest, validate
from packages.A.R16b.projects import ProjectError, Projects
from packages.A.R16e.audit import inspect_runs
from packages.A.R16e.jobs import Jobs
from .history import (_InvalidCandidate, _check_inputs, _recorded, _select, _time_columns,
                      _unique, _version_record)


def _linked(db, jobs, pid, candidate):
    if not isinstance(candidate["run_id"], str) or not re.fullmatch("run_[0-9a-f]{24}", candidate["run_id"]):
        return False
    item = jobs._get(db, pid, candidate["run_id"])
    run, result = item["run"], item["result"]
    request = run["request"]
    _check_inputs(request)
    if not result or request["task"] != "image_to_image":
        return False
    # 同一只读连接核对原始登记，重复键不能在二次解析时被覆盖。
    vid = request["source_view_id"]
    row = db.exec_driver_sql(
        "SELECT record,sha256 FROM source_views WHERE project_id=? AND view_id=?",
        (pid, vid)).first()
    if not row or type(row[0]) is not str:
        return False
    view = json.loads(row[0], object_pairs_hook=_unique)
    validate(view, "source_view")
    if digest(view) != row[1] or view["project_id"] != pid or view["source_view_id"] != vid:
        return False
    # 版本 1 只关联本机校样。即使通用结构和摘要有效，也不能接收未登记的视图。
    verification = view["verification"]
    ref = verification["registration_ref"]
    if (verification["status"] != "verified" or not isinstance(ref, str) or not clean(ref)
            or view["variant_id"] is not None or view["view_type"] == "unknown"):
        return False
    return (candidate["simulated"] is True
            and type(candidate["attempt_no"]) is int
            and candidate["attempt_no"] == run["effective_attempt_no"]
            and candidate["result_id"] == result["result_id"]
            and candidate["asset_id"] == result["asset_id"]
            and candidate["sha256"] == item["output"]["sha256"]
            and candidate["source_view_id"] == view["source_view_id"]
            and candidate["original_id"] == view["asset_id"]
            and request["input_asset_id"] == view["normalization"]["asset_id"]
            and digest(candidate["settings"]) == digest(request["settings"])
            and digest(candidate["brief"]) == digest(request["brief"])
            and re.fullmatch("[0-9a-f]{64}", candidate["configuration"]) is not None)


def inspect_history(workspace, pid):
    if not workspace.store.read_only:
        raise ProjectError("READ_ONLY_REQUIRED")
    jobs = Jobs(workspace)
    with workspace.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        report = inspect_runs(workspace, pid)
        issues, known = [], set()
        if report["simulated_results"] is not None:
            query = _select(_time_columns(db)) + " WHERE project_id=? ORDER BY rowid"
            rows = db.exec_driver_sql(query, (pid,)).all()
            for index, (vid, raw, when, checksum) in enumerate(rows, 1):
                try:
                    _recorded(pid, vid, when, checksum)
                    data = _version_record(raw, pid, vid)
                    parent = data["parent"]
                    if parent is not None and parent not in known:
                        issues.append(dict(row=index, code="PARENT_UNVERIFIED"))
                    elif not _linked(db, jobs, pid, data["candidate"]):
                        issues.append(dict(row=index, code="RESULT_MISMATCH"))
                    else:
                        known.add(vid)
                except _InvalidCandidate:
                    issues.append(dict(row=index, code="RESULT_MISMATCH"))
                except (ProjectError, TypeError, KeyError, AttributeError, ValueError,
                        RecursionError, OverflowError, IndexError):
                    issues.append(dict(row=index, code="INVALID_VERSION"))
        if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
            raise ProjectError("VERSION_STALE")
    return dict(run_rows=report["rows"], run_issues=report["issues"], version_issues=issues,
                versions_checked=report["simulated_results"] is not None,
                linked_versions=len(known) if known and not issues else None)


def main():
    parser = argparse.ArgumentParser(description="核对停写副本中的模拟任务和设计版本登记", allow_abbrev=False)
    parser.add_argument("root", type=Path, help="图生图停写副本绝对目录")
    parser.add_argument("project", help="本机项目编号")
    args = parser.parse_args()
    try:
        workspace = Projects(args.root, read_only=True).for_owner("local")
        report = inspect_history(workspace, args.project)
    except (ProjectError, SQLAlchemyError, sqlite3.DatabaseError, OSError, ValueError, RuntimeError):
        parser.error("无法稳定核对版本登记。请检查完整副本、项目与数据库版本，确认停写后再查")
    print(json.dumps(report, indent=2))
    if report["linked_versions"] is None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

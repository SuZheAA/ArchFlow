"""只读核对停写副本中单个项目的模拟任务登记。只输出行序和问题，不打开图片。"""
import argparse
import json
from pathlib import Path
import sqlite3

from sqlalchemy.exc import SQLAlchemyError

from packages.A.R02b.compiler import validate
from packages.A.R16b.projects import ProjectError, Projects
from packages.A.R16c.archive import Archive, read_scope
from .jobs import _check_output_links, _check_receipts, _record, _unique_keys as _unique_keys


def _result(item, archive, db):
    issue = _check_output_links(item)
    if issue:
        return issue
    run, output = item["run"], item["output"]
    if run["status"] != "succeeded":
        return "INTERRUPTION_UNCONFIRMED" if run["status"] == "running" else None
    current = archive._get(db, run["project_id"], output["asset_id"])
    if current != output:
        return "OUTPUT_CHANGED"
    return None


def inspect_runs(workspace, pid):
    """行序从 1 开始，仅对本项目当前副本按登记顺序编号。任何问题都不出具可计数总数。"""
    if not workspace.store.read_only:
        raise ProjectError("READ_ONLY_REQUIRED")
    issues, attempts, results = [], {}, {}
    archive = Archive(workspace)
    with workspace.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        read_scope(workspace, pid, "tasks")
        encoding = db.exec_driver_sql("PRAGMA encoding").scalar_one()
        rows = db.exec_driver_sql(
            "SELECT CASE WHEN typeof(run_id)='text' THEN CAST(run_id AS BLOB) END,"
            " CASE WHEN typeof(idem)='text' THEN CAST(idem AS BLOB) END,"
            " CASE WHEN typeof(record)='text' THEN CAST(record AS BLOB) END"
            " FROM runs WHERE project_id=? ORDER BY rowid", (pid,)).all()
        for index, row in enumerate(rows, 1):
            try:
                rid, key, raw = (value.decode(encoding) if value is not None else None for value in row)
                item = _record((pid, rid, key, raw))
                run = item["run"]
                validate(run, "run")
                if item["mode"] != "simulated":
                    issues.append(dict(row=index, code="UNSUPPORTED_MODE"))
                    continue
                for attempt in run["attempts"]:
                    first = attempts.setdefault(attempt["attempt_id"], index)
                    if first != index:
                        issues.append(dict(row=index, related_row=first, code="DUPLICATE_ATTEMPT"))
                issue = _check_receipts(run) or _result(item, archive, db)
                if issue:
                    issues.append(dict(row=index, code=issue))
                elif item["result"]:
                    first = results.setdefault(item["result"]["result_id"], index)
                    if first != index:
                        issues.append(dict(row=index, related_row=first, code="DUPLICATE_RESULT"))
            except (ProjectError, TypeError, ValueError, KeyError, AttributeError,
                    IndexError, OverflowError, RecursionError):
                issues.append(dict(row=index, code="INVALID_RECORD"))
        if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
            raise ProjectError("VERSION_STALE")
    return dict(rows=len(rows), issues=issues, simulated_results=len(results) if rows and not issues else None)


def main():
    parser = argparse.ArgumentParser(description="只核对本机模拟任务登记，不核验图像、授权或版本", allow_abbrev=False)
    parser.add_argument("root", type=Path, help="停写副本绝对目录")
    parser.add_argument("project", help="本机项目编号")
    args = parser.parse_args()
    try:
        store = Projects(args.root, read_only=True)
        report = inspect_runs(store.for_owner("local"), args.project)
    except (ProjectError, SQLAlchemyError, sqlite3.DatabaseError, OSError, ValueError, RuntimeError):
        parser.error("未取得稳定清单。请核对项目、权限及完整副本，确认停写后再查")
    print(json.dumps(report, indent=2))
    if report["simulated_results"] is None:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

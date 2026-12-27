"""仅在确认本机模拟进程已中断后，给对应的一次尝试记失败。"""
import argparse
import sqlite3
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from packages.A.R02b.compiler import digest
from packages.A.R16b.projects import ProjectError, Projects
from packages.A.R16e.jobs import Jobs, failure, uid
from .workflow import Workflow, _closing_capability, capability


def confirm(flow, pid, key, rid, expected):
    if type(expected) is not int or expected < 1:
        raise ProjectError("PARAMETER_INVALID")

    class Pending(Jobs):
        def _get(self, db, project, run_id):
            # receive 在 BEGIN IMMEDIATE 后调用。只检查身份，不读原图或运行模型。
            item = super()._get(db, project, run_id)
            run = item["run"]
            config = flow.configs._stored(project, key)
            if (item["mode"] != "simulated" or config["mode"] != "simulated"
                    or run["project_id"] != project or run["run_id"] != run_id
                    or run["request"]["task"] != "image_to_image"
                    or run["request_sha256"] != digest(config["request"])):
                raise ProjectError("SOURCE_MISMATCH")
            attempts = run["attempts"]
            if (run["status"] != "running" or len(attempts) != expected
                    or attempts[-1]["attempt_no"] != expected
                    or attempts[-1]["status"] != "running"
                    or run["effective_attempt_no"] is not None
                    or item["result"] is not None or item["output"] is not None):
                raise ProjectError("STATE_INCONSISTENT")
            self.closing = _closing_capability(flow, config)
            return item

        def _writable(self, item):
            Jobs(self.ws, simulated=[self.closing])._writable(item)
            if self.closing["capability_id"] != capability()["capability_id"]:
                error["retryable"] = False

    try:
        error = failure("INTERRUPTED", "已确认本机模拟中断")
        item = Pending(flow.archive.ws).receive(pid, rid, expected, uid("receipt"), error=error)
    except (TypeError, KeyError, IndexError, ValueError) as exc:
        raise ProjectError("STATE_INCONSISTENT") from exc
    return item["run"]["status"]


def main():
    cli = argparse.ArgumentParser(allow_abbrev=False, description="确认本机图生图模拟已中断，仅将对应尝试记为失败")
    cli.add_argument("root", type=Path)
    cli.add_argument("project")
    cli.add_argument("configuration")
    cli.add_argument("run")
    cli.add_argument("attempt", type=int)
    cli.add_argument("--confirmed-stopped", action="store_true", required=True)
    args = cli.parse_args()
    if not args.root.is_absolute() or not (args.root / "archflow.db").is_file():
        cli.error("请指定现有项目库绝对路径")
    try:
        projects = Projects(args.root)
        if (args.root / "archflow.db").stat().st_size == 0:
            cli.error("无法访问项目库，数据库为空")
        flow = Workflow(projects.for_owner("local"))
        print(confirm(flow, args.project, args.configuration, args.run, args.attempt))
    except ProjectError as exc:
        cli.error(str(exc))
    except (SQLAlchemyError, sqlite3.DatabaseError, OSError):
        cli.error("无法访问项目库，请检查占用情况和数据库完整性")


if __name__ == "__main__":
    main()

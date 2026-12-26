"""按内容摘要重开版本。在项目内读回，既不导出副本也不重跑模型。"""
import argparse
import json
import sqlite3
from pathlib import Path
from secrets import token_urlsafe

from sqlalchemy.exc import SQLAlchemyError

from packages.A.R02b.compiler import digest
from packages.A.R04c.workflow import Workflow
from packages.A.R08a.history import History
from packages.A.R16b.projects import ProjectError, Projects
from packages.A.R16c.archive import check_rights
from packages.A.R17b.preview import Preview, application


def _decision(bundle):
    node = bundle["chain"][-1]
    return dict(decision=node["decision"], recorded_at=node.get("recorded_at"))


class Version:
    """每次读取重新核验依赖。返回的 bytes 只供当次本机使用。"""

    def __init__(self, flow, pid, version):
        self.history = History(flow)
        self.pid, self.version = pid, version

    def _restore(self):
        flow, pid = self.history.flow, self.pid
        chain = self.history.trace(pid, self.version)
        for node in chain:
            ref = node["candidate"]
            config = flow.configs._stored(pid, ref["configuration"])
            req = config["request"]
            brief = req["brief"]
            snap = flow.templates.load(pid, brief["design_brief_id"], brief["version"],
                                       req["capability_id"])
            if (snap["snapshot_sha256"] != config["template_sha256"]
                    or snap["prompt"] != req["prompt"]
                    or snap["versions"]["capability"] != [req["capability_id"], digest(config["capability"])]
                    or req["task"] != "image_to_image" or req["controls"]
                    or req["parent_result_id"] is not None):
                raise ProjectError("SOURCE_MISMATCH")
        images = {name: flow.archive.read(pid, aid) for name, aid in (
            ("original", ref["original_id"]), ("normalized", req["input_asset_id"]),
            ("output", ref["asset_id"]))}
        source = config["reference"]
        for name, expected in (("original", source["original_sha256"]),
                               ("normalized", source["normalized_sha256"]),
                               ("output", ref["sha256"])):
            if images[name][0]["sha256"] != expected or images[name][0]["role"] != name:
                raise ProjectError("DIGEST_MISMATCH")
        return dict(version=self.version, chain=chain, template=snap, request=req,
                    capability=config["capability"], view=source["view"], images=images,
                    simulated=True)

    def _consistent(self, operation):
        try:
            with self.history.ws.store.engine.connect() as db:
                stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
                bundle = self._restore()
                result = operation(bundle)
                for row, _ in bundle["images"].values():
                    check_rights(row["rights"])
                if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
                    raise ProjectError("VERSION_STALE")
                return result
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError) as exc:
            raise ProjectError("STATE_INCONSISTENT") from exc

    def restore(self):
        return self._consistent(lambda bundle: bundle)

    def read(self, number=None, image=None):
        def preview(bundle):
            ref = bundle["chain"][-1]["candidate"]
            panel = Preview(self.history.flow, self.pid, ref["configuration"], ref["run_id"])
            chosen = ref["attempt_no"] if number is None else number
            result = panel.read(chosen, image)
            if image is not None:
                if result != bundle["images"][image]:
                    raise ProjectError("SOURCE_MISMATCH")
                return result
            if result["effective"] != ref["attempt_no"]:
                raise ProjectError("STATE_INCONSISTENT")
            req = bundle["request"]
            return dict(result, retryable=False, version=self.version,
                        brief_version=req["brief"]["version"], model=bundle["capability"]["model"],
                        settings=req["settings"], **_decision(bundle))
        return self._consistent(preview)

    def retry(self, expected):
        raise ProjectError("STATE_INCONSISTENT")


def main():
    cli = argparse.ArgumentParser(description="本地按版本号恢复，只读模拟结果")
    cli.add_argument("root", type=Path, help="含 archflow.db 的项目库绝对路径")
    cli.add_argument("project")
    cli.add_argument("versions", nargs="+", help="依次打开的完整版本摘要")
    cli.add_argument("--port", type=int, help="指定本机端口时打开对照服务")
    args = cli.parse_args()
    if (not args.root.is_absolute() or not (args.root / "archflow.db").is_file()
            or args.port is not None and not 1024 <= args.port <= 65535):
        cli.error("请核对项目库和端口")
    try:
        projects = Projects(args.root, read_only=True)
        with projects.engine.connect() as db:
            has_versions = db.exec_driver_sql(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='iterations'"
            ).first()
        if not has_versions:
            cli.error("无法访问项目库，缺少版本表。请核实库版本，从完整备份恢复后再试")
        flow = Workflow(projects.for_owner("local"))
        panels = [Version(flow, args.project, v) for v in args.versions]
        rows = []
        for panel in panels:
            bundle = panel.restore()
            req = bundle["request"]
            rows.append(dict(version=panel.version, brief=req["brief"], settings=req["settings"],
                             **_decision(bundle),
                             model=bundle["capability"]["model"], simulated=True,
                             images={k: row["sha256"] for k, (row, _) in bundle["images"].items()}))
    except ProjectError as exc:
        if str(exc) == "DATABASE_RECOVERY_REQUIRED":
            cli.error("无法访问项目库，数据库缺失或为空。请从完整备份恢复")
        if str(exc) == "WAL_REQUIRED":
            cli.error("无法访问项目库，日志模式不符。请核对项目目录和完整备份")
        cli.error(str(exc))
    except (SQLAlchemyError, sqlite3.DatabaseError, OSError):
        cli.error("无法访问项目库，请检查占用情况和数据库完整性")
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    if args.port is not None:
        import uvicorn
        token = token_urlsafe(32)
        print(f"本机只读对照 http://127.0.0.1:{args.port}/#{token}", flush=True)
        uvicorn.run(application(panels, args.port, token), host="127.0.0.1",
                    port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()

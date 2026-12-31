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


class _TemplateProblem(ProjectError):
    """保留原有错误码，供命令行区分模板缺失、错版与读取期间的写入。"""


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
            try:
                snap = flow.templates.load(pid, brief["design_brief_id"], brief["version"],
                                           req["capability_id"])
            except ProjectError as exc:
                if str(exc) in ("REF_MISSING", "VERSION_STALE"):
                    raise _TemplateProblem(str(exc)) from exc
                raise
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
                assets = _assets(self.history.flow, self.pid, bundle)
                configs = _configs(bundle)
                result = operation(bundle, assets, configs)
                _recheck_configs(self.history.flow, self.pid, configs)
                _confirm(db, stamp, self.history.flow, self.pid, assets)
                return result
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError) as exc:
            raise ProjectError("STATE_INCONSISTENT") from exc

    def restore(self):
        return self._consistent(lambda bundle, _assets, _keys: bundle)

    def compare(self, other):
        """仅核对已开放的本机版本。受信调用者不能混用不同项目或工作区。"""
        flow = self.history.flow
        if (not isinstance(other, Version) or other.history.flow is not flow
                or other.pid != self.pid or other.version == self.version):
            raise ProjectError("SOURCE_MISMATCH")

        def differences(left, assets, configs):
            right = other.restore()
            a, b = left["view"], right["view"]
            if (a["host"]["kind"] != b["host"]["kind"] or a["projection"] != b["projection"]
                    or left["images"]["original"][1] != right["images"]["original"][1]):
                raise ProjectError("SOURCE_MISMATCH")
            # 只给出逐项比较结果，不能从此处读出模板、相机或提示正文。
            first, second = left["request"], right["request"]
            same = dict(camera=digest(a["camera"]) == digest(b["camera"]),
                        normalized=left["images"]["normalized"][1] == right["images"]["normalized"][1],
                        template=left["template"]["snapshot_sha256"] == right["template"]["snapshot_sha256"],
                        prompt=digest(first["prompt"]) == digest(second["prompt"]),
                        model=left["capability"]["model"] == right["capability"]["model"],
                        settings=digest(first["settings"]) == digest(second["settings"]))
            assets.update(_assets(flow, self.pid, right))
            _recheck(flow, self.pid, assets)
            configs.update(_configs(right))
            return dict(versions=[self.version, other.version], same=same)

        return self._consistent(differences)

    def read(self, number=None, image=None):
        def preview(bundle, _assets, _keys):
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


def _assets(flow, pid, bundle):
    """父版可能引用另一视图，不能用子版的标准图代表整条链。"""
    assets = {row["asset_id"] for row, _ in bundle["images"].values()}
    for node in bundle["chain"][:-1]:
        ref = node["candidate"]
        request = flow.configs._stored(pid, ref["configuration"])["request"]
        assets.update((ref["original_id"], request["input_asset_id"], ref["asset_id"]))
    return assets


def _confirm(db, stamp, flow, pid, assets):
    # 到期不改变 data_version。耗时操作完成后再对全部登记检查时效。
    permissions = [flow.archive._get(db, pid, aid)["rights"] for aid in assets]
    if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
        raise ProjectError("VERSION_STALE")
    for permission in permissions:
        check_rights(permission)
    # 长链的逐项检查期间也可能发生撤权提交。
    if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
        raise ProjectError("VERSION_STALE")


def _recheck(flow, pid, assets):
    rights = [flow.archive.read(pid, aid)[0]["rights"] for aid in assets]
    for permission in rights:
        check_rights(permission)


def _configs(bundle):
    return {node["candidate"]["configuration"] for node in bundle["chain"]}


def _recheck_configs(flow, pid, keys):
    # 项目配置存放于独立文件，其他版本读取期间的变化不会改变 SQLite 的 data_version。
    for key in sorted(keys):
        flow.configs._stored(pid, key)


def _selection(flow, pid, versions, with_parent):
    """核对整批后才返回可打印的摘要。不要跨版本保留图像字节。"""
    panels, rows, assets, configs = [], [], set(), set()

    def collect(version):
        panel = Version(flow, pid, version)
        bundle = panel.restore()
        req = bundle["request"]
        assets.update(_assets(flow, pid, bundle))
        configs.update(_configs(bundle))
        panels.append(panel)
        rows.append(dict(version=version, brief=req["brief"], settings=req["settings"],
                         **_decision(bundle), model=bundle["capability"]["model"], simulated=True,
                         images={k: row["sha256"] for k, (row, _) in bundle["images"].items()}))
        return bundle["chain"][-1]["parent"], bundle["view"]

    with flow.archive.ws.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        for version in versions:
            parent, view = collect(version)
            if with_parent:
                if parent is None:
                    raise ProjectError("REF_MISSING")
                _, parent_view = collect(parent)
                if parent_view != view:
                    raise ProjectError("SOURCE_MISMATCH")
        # 每次 restore 只能覆盖该次读取。输出前重查先前各版的素材授权及并发提交。
        if len(panels) > 1:
            _recheck(flow, pid, assets)
            _recheck_configs(flow, pid, configs)
        _confirm(db, stamp, flow, pid, assets)
    return panels, rows


def main():
    cli = argparse.ArgumentParser(description="本地按版本号恢复，只读模拟结果", allow_abbrev=False)
    cli.add_argument("root", type=Path, help="含 archflow.db 的项目库绝对路径")
    cli.add_argument("project")
    cli.add_argument("versions", nargs="+", help="依次打开的完整版本摘要")
    cli.add_argument("--port", type=int, help="指定本机端口时打开对照服务")
    cli.add_argument("--with-parent", action="store_true", help="只为一个版本同时打开同一来源视图的直接父版")
    args = cli.parse_args()
    if args.with_parent and len(args.versions) != 1:
        cli.error("接续父版时请只指定一个子版")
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
        panels, rows = _selection(flow, args.project, args.versions, args.with_parent)
    except _TemplateProblem as exc:
        reason = "缺少原提示模板或对应模型记录" if str(exc) == "REF_MISSING" else "原提示模板版本不符"
        cli.error(f"{reason}，请核对父子链各版的模板登记，必要时从完整备份恢复。不能用最新版替代。")
    except ProjectError as exc:
        if str(exc) == "DATABASE_RECOVERY_REQUIRED":
            cli.error("无法访问项目库，数据库缺失或为空。请从完整备份恢复")
        if str(exc) == "WAL_REQUIRED":
            cli.error("无法访问项目库，日志模式不符。请核对项目目录和完整备份")
        if str(exc) == "VERSION_STALE":
            cli.error("读取期间检测到版本变动，请在写入结束后重新核对整批版本")
        if args.with_parent and str(exc) in ("REF_MISSING", "SOURCE_MISMATCH"):
            cli.error("无法读取父子版本，请核对直接父版、来源视图和文件")
        cli.error(str(exc))
    except (SQLAlchemyError, sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, AttributeError):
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

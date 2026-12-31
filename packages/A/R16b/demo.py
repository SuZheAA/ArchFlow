"""使用独立数据库运行项目模块，工作台接入时复用 routes.install。"""
import argparse
from pathlib import Path
from shutil import copytree, which
import os
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

import uvicorn
from alembic.util.exc import CommandError
from sqlalchemy.exc import DatabaseError
from fastapi.staticfiles import StaticFiles

from .projects import ProjectError, RollbackJournalError
from .routes import local_app


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("data", type=Path)
    parser.add_argument("--workbench", action="store_true")
    parser.add_argument("--studio-record", type=Path, action="append", default=[],
                        help="选择独立图生图库中的任务 JSON 绝对路径，可重复")
    parser.add_argument("--allow-simulated-write", action="store_true")
    parser.add_argument("--allow-version-save", action="store_true", help="校样库已有版本表时允许保存版本")
    parser.add_argument("--resume-parent", nargs=2, action="append", default=[], metavar=("RECORD", "VERSION"),
                        help="校样任务文件名和历史父版完整版本号，可重复")
    args = parser.parse_args()
    if args.resume_parent and not (args.studio_record and args.allow_version_save):
        parser.error("接续父版须指定校样任务并启用版本保存")
    if args.allow_version_save and not args.studio_record:
        parser.error("版本保存只适用于明确选择的隔离校样库")
    if bool(args.studio_record) != args.allow_simulated_write or (args.studio_record and not args.workbench):
        parser.error("校样入口须同时提供 --workbench、--studio-record 和 --allow-simulated-write")
    here = Path(__file__).resolve().parent
    runtime = Path(sys.prefix).parent / "engineering/ci"
    if not args.data.is_absolute() or args.data.resolve().is_relative_to(here.parents[2]):
        parser.error("请使用仓库之外的专用本地绝对路径")
    if not (runtime / "node_modules").is_dir():
        parser.error("请使用 CI 虚拟环境")
    if any(runtime.glob("archflow-ui-*")):
        print("发现其他或上次留下的界面构建目录。确认服务已停止后再核查，程序不会自动删除。")
    with TemporaryDirectory(prefix="archflow-ui-", dir=runtime) as directory:
        dest = copytree(here / "ui", Path(directory) / "ui")
        tools = runtime / "node_modules"
        tsc = tools / ".bin" / ("tsc.cmd" if os.name == "nt" else "tsc")
        subprocess.run([str(tsc), "--noEmit"], cwd=dest, check=True)
        subprocess.run([which("node"), str(tools / "vite/bin/vite.js"), "build",
                        "--base", "/projects/" if args.studio_record else "/"], cwd=dest, check=True,
                       env=dict(os.environ, VITE_WORKBENCH="1" if args.workbench else "0"))
        try:
            if args.studio_record:
                from secrets import token_urlsafe
                from .studio_entry import combined
                token = token_urlsafe(32)
                app = combined(args.data, args.studio_record, dest / "dist", token,
                               allow_version_save=args.allow_version_save, resume_parents=args.resume_parent)
                print(f"本机项目与隔离校样 http://127.0.0.1:8789/projects/#{token}", flush=True)
            elif args.workbench:
                from .workbench import create
                app = create(args.data)
            else:
                app = local_app(args.data, "local")
        except CommandError:
            parser.error("无法核对项目库的迁移版本。请检查主目录是否误选为校样库，核对程序版本和完整备份")
        except DatabaseError:
            parser.error("无法访问项目库，请检查占用情况和数据库完整性")
        except RollbackJournalError:
            parser.error("发现非空回滚日志，请保留原目录和日志。仅在确认首次建库中断且从未保存数据时，"
                         "才可改用新空目录重新建库。其余情况请停机核对完整备份")
        except ProjectError as exc:
            if args.studio_record:
                parser.error("不能启动。请检查两个独立库、所选任务、授权和版本表")
            if str(exc) in {"INVALID_DATABASE", "DATABASE_RECOVERY_REQUIRED", "WAL_REQUIRED"}:
                parser.error("无法确认项目库或日志模式，已停止启动。请核对专用目录并在新目录验证完整备份")
            raise
        if not args.studio_record:
            app.mount("/", StaticFiles(directory=dest / "dist", html=True))
        # 本机小规模 HTTP 服务。Windows 下浏览器重置连接时避免 Proactor 卡在退出阶段。
        loop = "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto"
        uvicorn.run(app, host="127.0.0.1", port=8789 if args.workbench else 8788,
                    access_log=False, loop=loop)


if __name__ == "__main__":
    # Uvicorn 退出后会重新发出信号。默认系统动作会跳过临时目录的清理。
    for event in (signal.SIGTERM, getattr(signal, "SIGBREAK", None)):
        if event is not None:
            signal.signal(event, signal.default_int_handler)
    try:
        main()
    except KeyboardInterrupt:
        pass

"""在停写的本机副本上只读核对上传原件。不修复、不认领、不读取派生图。"""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from sqlalchemy.exc import SQLAlchemyError

from packages.A.R16b.projects import ProjectError, Projects
from .archive import _check_image_metadata, _record, check_rights, read_scope


def _check_file(path, row, unchanged):
    try:
        check_rights(row["rights"])
        if not row["rights"]["authorization_ref"].strip():
            return "AUTH_DENIED"
        unchanged()
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or path.is_symlink() or path.resolve() != path):
            return "UNSAFE_FILE"
        if info.st_size != row["byte_length"]:
            return "DIGEST_MISMATCH"
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(info, opened) or opened.st_nlink != 1:
                return "UNSAFE_FILE"
            unchanged()
            check_rights(row["rights"])
            digest = file_digest(stream, "sha256").hexdigest()
            if digest == row["sha256"]:
                unchanged()
                check_rights(row["rights"])
                stream.seek(0)
                _check_image_metadata(stream, row)
        after = path.lstat()
        if (not os.path.samestat(info, after) or after.st_nlink != 1
                or (after.st_size, after.st_mtime_ns) != (info.st_size, info.st_mtime_ns)):
            return "FILE_CHANGED"
        if digest != row["sha256"]:
            return "DIGEST_MISMATCH"
    except ProjectError as exc:
        if str(exc) == "SOURCE_MISMATCH":
            return "INVALID_RECORD"
        if str(exc) != "AUTH_DENIED":
            raise
        return "AUTH_DENIED"
    except FileNotFoundError:
        return "MISSING_FILE"
    except OSError:
        return "READ_FAILED"
    return None


def inspect_originals(workspace, pid):
    if not workspace.store.read_only:
        raise ProjectError("READ_ONLY_REQUIRED")
    issues, registered, verified = [], set(), []
    derived = 0
    with workspace.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()

        def unchanged():
            if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
                raise ProjectError("VERSION_STALE")

        folder = read_scope(workspace, pid, "files")
        # 先取完游标，避免保留旧的 SQLite 读快照而察觉不到并发撤权。
        # 逐行解码。SQLite 允许 TEXT 中存在非法字节，驱动默认会在取整批结果时中止。
        encoding = db.exec_driver_sql("PRAGMA encoding").scalar_one()
        rows = db.exec_driver_sql(
            "SELECT CASE WHEN typeof(asset_id)='text' THEN CAST(asset_id AS BLOB) END,"
            " CASE WHEN typeof(record)='text' THEN CAST(record AS BLOB) END"
            " FROM assets WHERE project_id=? ORDER BY rowid", (pid,)
        ).all()
        for value, raw in rows:
            try:
                aid = value.decode(encoding) if value is not None else None
            except UnicodeDecodeError:
                aid = None
            if not aid or not re.fullmatch(r"ast_[0-9a-f]{24}", aid):
                issues.append(dict(asset_id=None, code="INVALID_RECORD"))
                continue
            registered.add(aid)
            try:
                row = _record(raw.decode(encoding) if raw is not None else None, pid, aid)
            except (ProjectError, UnicodeDecodeError):
                issues.append(dict(asset_id=aid, code="INVALID_RECORD"))
                continue
            if (row["role"] == "original") != (row["origin"]["type"] == "upload"):
                issues.append(dict(asset_id=aid, code="INVALID_RECORD"))
                continue
            if row["role"] != "original":
                derived += 1
                continue
            code = _check_file(folder / aid, row, unchanged)
            if code:
                issues.append(dict(asset_id=aid, code=code))
            else:
                verified.append(row["rights"])
        # 未登记项仅计数，既不递归也不读取。权限变化时不返回局部结果。
        extra = sum(p.name not in registered for p in folder.iterdir())
        for rights in verified:
            check_rights(rights)
        unchanged()
    return dict(verified_originals=len(verified), derived_not_checked=derived,
                unregistered_entries=extra, issues=issues)


def main():
    cli = argparse.ArgumentParser(description="在停写副本中核对上传原件，不检查派生图", allow_abbrev=False)
    cli.add_argument("root", type=Path, help="含 archflow.db 的专用库绝对路径")
    cli.add_argument("project", help="单个本机项目编号")
    args = cli.parse_args()
    try:
        store = Projects(args.root, read_only=True)
        result = inspect_originals(store.for_owner("local"), args.project)
    except (ProjectError, SQLAlchemyError, sqlite3.DatabaseError, OSError, ValueError, RuntimeError):
        cli.error("无法获得稳定的原件清单。请停止写入，核对项目、权限、数据库与完整备份")
    complete = bool(result["verified_originals"] and not result["issues"]
                    and not result["unregistered_entries"])
    if not complete:
        result["guidance"] = "原件未全部核实。请核对授权与备份，在独立目录恢复完整副本。不要覆盖原库或认领未登记文件。"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not complete:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

"""只从标准输入接收一次原决定。只读确认后，标准输出仅写版本号。"""
import json
from pathlib import Path
import re
import sqlite3
import sys

from sqlalchemy.exc import SQLAlchemyError

from packages.A.R04c.workflow import Workflow
from packages.A.R08a.history import History, _lookup_decision, _unique
from packages.A.R16b.projects import Projects, ProjectError


_LIMIT = 65536
_FIELDS = {"project_id", "configuration", "run_id", "attempt_no", "parent", "decision", "reason", "comment"}
_HINTS = {
    "REF_MISSING": "未核实原决定，请检查记录和引用是否完整，勿自动重交",
    "SOURCE_MISMATCH": "请核对原配置、运行和有效尝试号",
    "AUTH_DENIED": "请核对本项目与父链素材的授权",
    "VERSION_STALE": "项目正在变化，请稍后重新核对",
    "DIGEST_MISMATCH": "记录或文件校验失败，请核对备份",
}


def _request(stream):
    raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(data, dict) or data.keys() != _FIELDS:
        raise ValueError
    pid = data.pop("project_id")
    key = data.pop("configuration")
    rid = data.pop("run_id")
    for value, pattern in ((pid, "prj_[0-9a-z]{8,32}"), (key, "[0-9a-f]{64}"),
                           (rid, "run_[0-9a-f]{24}")):
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise ValueError
    _lookup_decision(pid, **data)
    return pid, key, rid, data


def main():
    if len(sys.argv) != 2 or sys.stdin is None or sys.stdin.isatty():
        print("请指定本机项目库绝对路径，通过标准输入传入一份 UTF-8 JSON 原决定", file=sys.stderr)
        return 2
    try:
        pid, key, rid, fields = _request(sys.stdin.buffer)
    except (OSError, ValueError, RecursionError, ProjectError):
        print("原决定格式不符，请核对字段和 UTF-8 编码", file=sys.stderr)
        return 2
    try:
        store = Projects(Path(sys.argv[1]), read_only=True)
        try:
            history = History(Workflow(store.for_owner("local")))
            version = history.locate(pid, key, rid, **fields)
        finally:
            store.engine.dispose()
    except ProjectError as exc:
        code = str(exc)
        print(code + " " + _HINTS[code] if code in _HINTS else "无法核实项目或原决定", file=sys.stderr)
        return 2
    except (SQLAlchemyError, sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError,
            AttributeError, RecursionError, OverflowError, IndexError):
        print("无法读取项目，请检查库与备份完整性", file=sys.stderr)
        return 2
    print(version)
    return 0


if __name__ == "__main__":
    sys.exit(main())

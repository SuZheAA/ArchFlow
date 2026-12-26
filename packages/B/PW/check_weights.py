"""PW 权重核验：逐件比对本机目录与固定清单，写出可复算的回执。

collect  逐件读取、核对、写出回执
verify   只凭回执复算每件结果和结论，不需要权重

不下载，不联网，不加载模型，不改动被检目录。
清单取自 packages/A/GPU/weights.py，环境编号取自 packages/B/PE 的回执，这里不另存副本。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from packages.A.GPU import weights  # noqa: E402
from packages.B.PE import env_fingerprint as pe  # noqa: E402

RECEIPT_VERSION = "pw-receipt 1.0"
SOURCES = ("packages/B/PW/check_weights.py", "packages/A/GPU/weights.py", "packages/A/GPU/models.json",
           "packages/B/PE/env_fingerprint.py")
FACTS = ("state", "bytes", "sha256", "git_blob")
UNREAD = ("missing", "link", "unreadable")
FIELDS = ("receipt_version", "created_at", "env_ref", "sources", "conclusion", "files", "facts")
NAMED = {"length": "大小不同", "digest": "摘要不同", "missing": "缺件", "link": "是链接或指向目录外", "unreadable": "读取失败"}


# ---------- 采集 ----------

def is_redirect(path: Path) -> bool:
    """路径本身是链接、目录联接或其他重解析点。3.11 没有 is_junction，is_symlink 也不认目录联接，因此直接看文件属性。"""
    info = os.lstat(path)
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def require_real_folder(folder: Path) -> None:
    """权重目录和全部上级都须是真实目录。inspect 只比较根目录以下的路径，根目录被替换时看不出来。"""
    path = folder.absolute()  # 不用 resolve 或 abspath，两者都会先消去要找的链接
    for place in (*reversed(path.parents), path):  # 从最外层查起，先遇到链接再谈目录是否存在
        if is_redirect(place):
            raise ValueError(f"权重目录{'' if place == path else '的上级'}是链接、目录联接或其他重解析点")
    if not path.is_dir():
        raise ValueError("权重目录须为真实目录")


def measure(path: Path, with_blob: bool) -> dict:
    """一次读完，同时算出判定所需的摘要。20 个小文件在清单里只有 Git 对象号，权重只有 SHA-256。"""
    size = path.stat().st_size
    whole, blob, count = hashlib.sha256(), hashlib.sha1(b"blob %d\0" % size), 0
    with path.open("rb") as handle:
        while chunk := handle.read(4 * pe.MIB):
            whole.update(chunk)
            if with_blob:
                blob.update(chunk)
            count += len(chunk)
    if count != size:
        raise OSError("读取期间文件变化")
    return {"state": "read", "bytes": size, "sha256": whole.hexdigest(), "git_blob": blob.hexdigest() if with_blob else None}


def inspect(folder: Path, row: dict) -> dict:
    absent = dict.fromkeys(FACTS)
    try:
        path = weights.target(folder, row)
        if path.resolve() != folder.resolve() / path.relative_to(folder):  # 含上级目录的链接和 Windows 目录联接
            return {**absent, "state": "link"}
    except (ValueError, OSError, RuntimeError):  # 指向目录外，或链接成环
        return {**absent, "state": "link"}
    try:
        return measure(path, not row["sha256"])
    except FileNotFoundError:
        return {**absent, "state": "missing"}
    except OSError:  # 只记类别，错误文字带本机路径
        return {**absent, "state": "unreadable"}


def unexpected(folder: Path, rows: list[dict]) -> list[str]:
    """清单之外的文件和链接。不进入链接指向的目录。"""
    def stop(error):
        raise error

    root, extra = folder.resolve(), []
    wanted = {f"{row['repo'].split('/')[1]}/{row['path']}" for row in rows}
    for base, folders, names in os.walk(root, onerror=stop):
        for name in list(folders):
            path = Path(base, name)
            if path.resolve() != path:
                folders.remove(name)
                extra.append(path.relative_to(root).as_posix() + "/")
        extra += [name for name in (Path(base, n).relative_to(root).as_posix() for n in names) if name not in wanted]
    return sorted(extra)


# ---------- 核对（纯函数，verify 会重放） ----------

def judge(row: dict, fact: dict) -> str:
    if fact["state"] != "read":
        return fact["state"]
    if fact["bytes"] != row["bytes"]:
        return "length"
    same = fact["sha256"] == row["sha256"] if row["sha256"] else fact["git_blob"] == row["blob"]
    return "ok" if same else "digest"


def evaluate(rows: list[dict], facts: dict) -> tuple[list[dict], str]:
    files = [{"repo": row["repo"], "revision": row["revision"], "path": row["path"], "status": judge(row, fact)}
             for row, fact in zip(rows, facts["files"])]
    good = all(item["status"] == "ok" for item in files) and facts["unexpected_count"] == 0
    return files, "pass" if good else "fail"


def source_digests() -> dict[str, str]:
    return {name: pe.text_sha256(ROOT / name) for name in SOURCES}


def build_receipt(folder: Path, env_ref: str, tell=lambda text: None) -> dict:
    require_real_folder(folder)
    rows, seen = weights.files(), []
    for number, row in enumerate(rows, 1):
        fact = inspect(folder, row)
        seen.append(fact)
        status = judge(row, fact)
        tell(f"{number:2}/{len(rows)} {'通过' if status == 'ok' else '不符，' + NAMED[status]}  "
             f"{row['repo'].split('/')[1]}/{row['path']}")
    extra = unexpected(folder, rows)
    for name in extra:
        tell(f"多余 {name}")
    # 多余文件的名字可能含个人信息，只在屏幕显示，回执只记数量
    facts = {"files": seen, "unexpected_count": len(extra), "free_mib": shutil.disk_usage(folder).free // pe.MIB}
    files, conclusion = evaluate(rows, facts)
    return {"receipt_version": RECEIPT_VERSION, "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "env_ref": env_ref, "sources": source_digests(), "conclusion": conclusion, "files": files, "facts": facts}


def environment(receipt) -> str:
    """只接受复算一致且全部通过的 Windows PE 回执。"""
    problems = pe.verify(receipt)
    if problems:
        raise ValueError("PE 回执未通过复算：" + "；".join(problems))
    if receipt["profile"] != "windows-gpu" or receipt["conclusion"] != "pass":
        raise ValueError("PE 回执须为 windows-gpu 且结论为 pass")
    return receipt["env_ref"]


# ---------- 复算 ----------

class Malformed(ValueError):
    """回执结构或字段格式不合要求。说明只含字段名，不含回执里的值。"""


def check_shape(receipt: dict, rows: list[dict]) -> None:
    """先核对全部字段和格式，再复算。采集只会写出这些字段，多一项或少一项都拒绝。"""
    def need(ok, what):
        if not ok:
            raise Malformed(f"回执结构无效：{what}")

    def keys(node, names, what):
        need(isinstance(node, dict) and set(node) == set(names), f"{what} 的字段须恰好是 {'、'.join(names)}")

    def digest(value, length=64):
        return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None

    def natural(value):  # bool 是 int 的子类，须排除
        return type(value) is int and value >= 0

    def utc(value):
        if not (isinstance(value, str) and re.fullmatch(r"[0-9]{4}(-[0-9]{2}){2}T[0-9]{2}(:[0-9]{2}){2}Z", value)):
            return False
        try:
            return bool(datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ"))
        except ValueError:
            return False

    keys(receipt, FIELDS, "回执")
    need(utc(receipt["created_at"]), "created_at 须为 UTC 时间，形如 2026-01-31T08:00:00Z")
    env_ref = receipt["env_ref"]
    need(isinstance(env_ref, str) and env_ref.startswith("env:") and digest(env_ref[4:]), "env_ref 格式")
    keys(receipt["sources"], SOURCES, "sources")
    need(all(map(digest, receipt["sources"].values())), "sources 摘要格式")
    need(receipt["conclusion"] in ("pass", "fail"), "conclusion")

    facts, files = receipt["facts"], receipt["files"]
    keys(facts, ("files", "unexpected_count", "free_mib"), "facts")
    for name in ("unexpected_count", "free_mib"):
        need(natural(facts[name]), f"{name} 须为非负整数")
    for name, items in (("files", files), ("facts.files", facts["files"])):
        need(isinstance(items, list) and len(items) == len(rows), f"{name} 件数")
    for number, (row, item, fact) in enumerate(zip(rows, files, facts["files"]), 1):
        keys(item, ("repo", "revision", "path", "status"), f"files 第 {number} 件")
        need(item["status"] in ("ok", *NAMED), f"files 第 {number} 件 status")
        what = f"facts.files 第 {number} 件"
        keys(fact, FACTS, what)
        if fact["state"] == "read":
            need(natural(fact["bytes"]), f"{what} bytes 须为非负整数")
            need(digest(fact["sha256"]), f"{what} sha256 格式")
            blob = fact["git_blob"]
            need(blob is None if row["sha256"] else digest(blob, 40), f"{what} git_blob 格式")
        else:
            need(fact["state"] in UNREAD, f"{what} state")
            need(all(fact[name] is None for name in FACTS[1:]), f"{what} 未读取却有结果")


def verify(receipt, env_ref: str | None = None) -> list[str]:
    if not isinstance(receipt, dict) or receipt.get("receipt_version") != RECEIPT_VERSION:
        return ["回执版本不受支持"]
    try:
        rows, now = weights.files(), source_digests()
        check_shape(receipt, rows)
        problems = [f"{name} 与本地文件不同" for name in SOURCES if receipt["sources"][name] != now[name]]
        files, conclusion = evaluate(rows, receipt["facts"])
        if files != receipt["files"]:
            problems.append("逐件结果无法复现")
        if conclusion != receipt["conclusion"]:
            problems.append("结论无法复现")
        if env_ref is not None and receipt["env_ref"] != env_ref:
            problems.append("环境编号与 PE 回执不同")
        return problems
    except Malformed as error:
        return [str(error)]
    except (KeyError, TypeError, AttributeError, ValueError):
        return ["回执结构不完整，无法复算"]


def load(path: Path):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("JSON 含重复字段")
        return dict(pairs)

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="PW 权重逐件核验，不下载")
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="核对目录并写出回执")
    collect.add_argument("--folder", type=Path, required=True, help="权重目录，下面是三个仓库名目录")
    collect.add_argument("--pe", type=Path, required=True, help="同一台机器的 PE 回执")
    collect.add_argument("--out", type=Path, required=True, help="仓库和权重目录之外的新文件")
    check = commands.add_parser("verify", help="只凭回执复算")
    check.add_argument("receipt", type=Path)
    check.add_argument("--pe", type=Path, help="同时核对环境编号")
    args = parser.parse_args(argv)
    try:
        env_ref = environment(load(args.pe)) if args.pe else None
        if args.command == "verify":
            receipt = load(args.receipt)
            problems = verify(receipt, env_ref)
            print("；".join(problems) or f"复算一致，结论 {receipt['conclusion']}")
            return int(bool(problems) or receipt["conclusion"] != "pass")
        folder, out = args.folder, args.out.resolve()
        require_real_folder(folder)
        # 先查完输出位置，免得读完 12 GB 才发现写不了
        if out.exists() or out.is_relative_to(folder.resolve()) or any((p / ".git").exists() for p in out.parents):
            raise ValueError("回执须是新文件，并放在仓库和权重目录之外")
        receipt = build_receipt(folder, env_ref, lambda text: print(text, flush=True))
        problems = verify(receipt, env_ref)
        if problems:  # 例如读取期间脚本或清单被改动
            raise ValueError("新回执未通过自检：" + "；".join(problems))
    except (ValueError, OSError, RecursionError) as error:
        print(f"拒绝执行：{error if type(error) is ValueError else type(error).__name__}", file=sys.stderr)
        return 2
    pe.write_receipt(receipt, out)
    bad = sum(item["status"] != "ok" for item in receipt["files"])
    print(f"结论 {receipt['conclusion']}：{len(receipt['files']) - bad} 件通过，{bad} 件不符，"
          f"多余 {receipt['facts']['unexpected_count']} 件")
    return int(receipt["conclusion"] != "pass")


if __name__ == "__main__":
    sys.exit(main())

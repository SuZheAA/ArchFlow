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
import shutil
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
NAMED = {"length": "大小不同", "digest": "摘要不同", "missing": "缺件", "link": "是链接或指向目录外", "unreadable": "读取失败"}


# ---------- 采集 ----------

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
        return fact["state"] if fact["state"] in NAMED else "unreadable"
    if fact["bytes"] != row["bytes"]:
        return "length"
    same = fact["sha256"] == row["sha256"] if row["sha256"] else fact["git_blob"] == row["blob"]
    return "ok" if same else "digest"


def evaluate(rows: list[dict], facts: dict) -> tuple[list[dict], str]:
    if len(facts["files"]) != len(rows):
        raise ValueError("件数不符")
    files = [{"repo": row["repo"], "revision": row["revision"], "path": row["path"], "status": judge(row, fact)}
             for row, fact in zip(rows, facts["files"])]
    good = all(item["status"] == "ok" for item in files) and facts["unexpected_count"] == 0
    return files, "pass" if good else "fail"


def source_digests() -> dict[str, str]:
    return {name: pe.text_sha256(ROOT / name) for name in SOURCES}


def build_receipt(folder: Path, env_ref: str, tell=lambda text: None) -> dict:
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

def verify(receipt, env_ref: str | None = None) -> list[str]:
    if not isinstance(receipt, dict) or receipt.get("receipt_version") != RECEIPT_VERSION:
        return ["回执版本不受支持"]
    try:
        problems, now = [], source_digests()
        if set(receipt["sources"]) != set(SOURCES):
            return ["来源清单不符"]
        problems += [f"{name} 与本地文件不同" for name in SOURCES if receipt["sources"][name] != now[name]]
        files, conclusion = evaluate(weights.files(), receipt["facts"])
        if files != receipt["files"]:
            problems.append("逐件结果无法复现")
        if conclusion != receipt["conclusion"]:
            problems.append("结论无法复现")
        if env_ref is not None and receipt["env_ref"] != env_ref:
            problems.append("环境编号与 PE 回执不同")
        return problems
    except (KeyError, TypeError, AttributeError, ValueError):
        return ["回执结构不完整，无法复算"]


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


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
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("权重目录须为真实目录")
        # 先查完输出位置，免得读完 12 GB 才发现写不了
        if out.exists() or out.is_relative_to(folder.resolve()) or any((p / ".git").exists() for p in out.parents):
            raise ValueError("回执须是新文件，并放在仓库和权重目录之外")
        receipt = build_receipt(folder, env_ref, lambda text: print(text, flush=True))
    except (ValueError, OSError) as error:
        print(f"拒绝执行：{error if type(error) is ValueError else type(error).__name__}", file=sys.stderr)
        return 2
    pe.write_receipt(receipt, out)
    bad = sum(item["status"] != "ok" for item in receipt["files"])
    print(f"结论 {receipt['conclusion']}：{len(receipt['files']) - bad} 件通过，{bad} 件不符，"
          f"多余 {receipt['facts']['unexpected_count']} 件")
    return int(receipt["conclusion"] != "pass")


if __name__ == "__main__":
    sys.exit(main())

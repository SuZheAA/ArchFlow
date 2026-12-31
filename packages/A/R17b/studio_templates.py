"""仅对操作者明确选中的现有配置开放同视图、同模板的其他版本。"""
from packages.A.R16b.projects import ProjectError


def catalog(flow, pid, primary, sources, alternatives, *, omit_denied=False):
    if len(set(sources)) != len(sources) or any(base not in primary for base, _ in alternatives):
        raise ProjectError("SOURCE_MISMATCH")
    rows, seen, denied = [], set(), set()
    with flow.archive.ws.store.engine.connect() as db:
        stamp = db.exec_driver_sql("PRAGMA data_version").scalar_one()
        for index, key in enumerate(sources):
            number = index if index < len(primary) else primary.index(alternatives[index-len(primary)][0])
            try:
                config = flow.configs.load(pid, key)
                if number != index:
                    base = flow.configs.load(pid, primary[number])
            except ProjectError as exc:
                if not omit_denied or exc.args != ("AUTH_DENIED",):
                    raise
                denied.add(number)
                continue
            req = config["request"]
            if number != index:
                # 新版可以改变编译提示与模板快照，但不可同时更换种子、模型或原图。
                original = base["request"]
                if (base["reference"] != config["reference"] or base["capability"] != config["capability"]
                        or original["brief"]["design_brief_id"] != req["brief"]["design_brief_id"]
                        or dict(req, brief=original["brief"], prompt=original["prompt"]) != original):
                    raise ProjectError("SOURCE_MISMATCH")
            version = req["brief"]["version"]
            if (number, version) in seen:
                raise ProjectError("SOURCE_MISMATCH")
            seen.add((number, version))
            rows.append(dict(index=index, view=number, version=version, configuration=key))
        if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
            raise ProjectError("VERSION_STALE")
    # 只过滤返回项，保留原序号。已打开的标签页仍按原序号与配置摘要核验。
    rows = [row for row in rows if row["view"] not in denied]
    if not rows:
        raise ProjectError("AUTH_DENIED")
    return sorted(rows, key=lambda row: (row["view"], row["index"]))

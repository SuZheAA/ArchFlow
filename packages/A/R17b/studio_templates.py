"""仅对操作者明确选中的现有配置开放同视图、同模板的其他版本。"""
from datetime import datetime

from packages.A.R16b.projects import ProjectError
from packages.A.R16c.archive import check_rights


def confirm_assets(flow, pid, db, stamp, assets, *, configs=()):
    """跨多个素材、父版或模板读取时，最后统一检查自然到期与其他连接提交。"""
    rights = [flow.archive._get(db, pid, aid)["rights"] for aid in assets]
    # 配置在独立文件中。读取整组素材后复核，随后再检查时效和数据库变动。
    for key in sorted(configs):
        flow.configs._stored(pid, key)
    for permission in rights:
        check_rights(permission)
    if db.exec_driver_sql("PRAGMA data_version").scalar_one() != stamp:
        raise ProjectError("VERSION_STALE")
    # 最早到期的原件、归一图或历史父版限制本次读取。不回传授权声明。
    return min((int(datetime.fromisoformat(row["expires_at"]).timestamp() * 1000)
                for row in rights if row["expires_at"]), default=None)


def catalog(flow, pid, primary, sources, alternatives, *, omit_denied=False):
    if len(set(sources)) != len(sources) or any(base not in primary for base, _ in alternatives):
        raise ProjectError("SOURCE_MISMATCH")
    rows, seen, denied = [], set(), set()
    dependencies = {}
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
            view = config["reference"]["view"]
            dependencies[number] = (view["asset_id"], view["normalization"]["asset_id"])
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
        assets = {aid for n, pair in dependencies.items() if n not in denied for aid in pair}
        confirm_assets(flow, pid, db, stamp, assets)
    # 只过滤返回项，保留原序号。已打开的标签页仍按原序号与配置摘要核验。
    rows = [row for row in rows if row["view"] not in denied]
    if not rows:
        raise ProjectError("AUTH_DENIED")
    return sorted(rows, key=lambda row: (row["view"], row["index"]))

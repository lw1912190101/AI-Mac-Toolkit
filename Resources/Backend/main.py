"""JSON-lines IPC for the offline migration assistant."""
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import platform
import shutil
import sys

# Isolated Python deliberately omits the script directory from its module path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import acceptance
from archive_engine import create_archive, verify_archive
from history_check import human_summary, inspect_history
from image_store import INNER, new_image, open_image
from profiles import (APP_IDS, inside, known_projects, require_idle, size_of,
                      sources, state_dir, sync_required, targets)
from project_paths import project_targets, project_target_from_journal
from restore_engine import (list_restores, preview_restore, recover_pending,
                            restore_archive, save_acceptance_checks, undo_restore)


def emit(**message):
    print(json.dumps(message, ensure_ascii=False), flush=True)


def log(text):
    emit(log=text)


def gib(size):
    return f"{size / 1024**3:.2f} GiB"


def required_space(size, entries):
    return int(size * 1.05) + 4096 * entries + 192 * 1024**2


def inventory(roots, log):
    sizes = {}
    entries = 0
    for key, source in roots.items():
        log(f"统计文件大小　{source}")
        try:
            sizes[key], n = size_of(source)
        except FileNotFoundError:
            raise ValueError(f"扫描时有文件移动或被应用删除。请退出相关应用后重新扫描：{source}")
        entries += n
    return sizes, entries


def _text_paths(mapping):
    return "\n".join(f"  {k} → {v}" for k, v in mapping.items())


def _notes(suggestions):
    if not suggestions:
        return ""
    return ("\n\nCodex 或 Antigravity 已登记且仍在本机的其他工作目录（可在“其他项目文件夹”中批量勾选）：\n"
            + "\n".join(suggestions))


def scan(req, home, log):
    omissions = []
    roots, apps, extra = sources(home, req.get("projects", []), omissions=omissions)
    project_targets(home, {"source_home":str(home), "extra_projects":extra}, roots)
    sizes, entries = inventory(roots, log)
    total = sum(sizes.values())
    lines = [f"{len(roots)} 项，共 {gib(total)}。建议备份盘至少留有 {gib(required_space(total,entries))}。",
             "已检出软件　" + "、".join(f"{a['name']} {a['version']}" for a in apps.values())]
    active = sync_required(roots)
    if active:
        lines.append("当前相关应用或后台进程仍在运行。请在开始备份前退出。")
    lines += [f"{gib(sizes[k])}　{p}" for k,p in roots.items()]
    candidates = known_projects(roots, home)
    if omissions:
        lines += ["以下附属数据未取得读取权限：", *omissions]
    return {"summary": "\n".join(lines) + _notes(candidates), "project_candidates": candidates}


def selected_image(req):
    raw = req.get("image")
    if not isinstance(raw,str) or not Path(raw).is_absolute():
        raise ValueError("请选择磁盘映像的完整位置。")
    return Path(raw)


def backup(req,home,log):
    omissions = []
    roots, apps, extra = sources(home, req.get("projects", []), omissions=omissions)
    require_idle(roots)
    dest = selected_image(req)
    if any(inside(dest, p) for p in roots.values()):
        raise ValueError("映像的保存位置位于本次要备份的目录内。请改选移动硬盘或其他文件夹。")
    project_targets(home, {"source_home":str(home), "extra_projects":extra}, roots)
    sizes, entries = inventory(roots, log)
    total = sum(sizes.values())
    space = required_space(total,entries)
    free = shutil.disk_usage(dest.parent).free
    if free < space:
        raise ValueError(f"所选磁盘还剩 {gib(free)}，本次备份预计需要 {gib(space)}。请换一块空间足够的硬盘。")
    require_idle(roots)
    meta = {"profile_version": 1, "source_home": str(home), "source_arch": platform.machine(),
            "source_os": platform.mac_ver()[0], "created": datetime.now(timezone.utc).isoformat(),
            "apps": apps, "extra_projects": extra, "omissions": omissions, "source_paths": {k:str(p) for k,p in roots.items()}}
    log("在旧 Mac 的原始目录中盘点聊天和可识别附件。")
    source_history = inspect_history(roots, log)
    source_stage = acceptance.measure(roots, source_history)
    meta["source_evidence"] = {"version": 1, "stage": source_stage}
    require_idle(roots)
    def seal(payload, info):
        require_idle(roots)
        info["history"] = inventory_guard(payload, source_history, log)
        acceptance.check_source(info, acceptance.measure(payload, info["history"]))
        meta["history"] = info["history"]
        if not info["history"]:
            raise ValueError("迁移范围内没有可识别的聊天目录。请核对数据位置。")
        log(human_summary(info["history"]))
        require_idle(roots)
    with new_image(dest, total, req["password"], log) as mount:
        create_archive(mount / INNER, roots, meta, log, before_seal=seal, skip_sockets=True)
    omitted = "\n\n未纳入的附属数据：\n" + "\n".join(omissions) if omissions else ""
    return {"summary": f"已保存并重新打开核验加密备份：\n{dest}\n\n" + human_summary(meta["history"])
            + omitted + "\n\n请将此映像和迁移助手复制到新 Mac。新机验收前请保留原机和备份密码。"}


def inventory_guard(paths, expected, log):
    result = inspect_history(paths, log)
    if not expected or result != expected:
        raise ValueError("聊天文件、索引行数或会话 ID 摘要与创建备份时不一致。校验未通过。")
    return result


def preview_key(archive, mapping):
    roots = {}
    for key,path in mapping.items():
        try:
            info = path.lstat()
            identity = [info.st_dev, info.st_ino, info.st_mode, info.st_mtime_ns]
        except FileNotFoundError:
            identity = None
        roots[key] = [str(path), identity]
    data = json.dumps(roots, ensure_ascii=True, sort_keys=True).encode()
    return hashlib.sha256((archive / "complete.sha256").read_bytes() + data).hexdigest()


def _osver(v):
    return tuple(int(n) for n in (v + ".0.0").split(".")[:3])


def _machine_note(meta, home):
    notes = []
    if meta["source_home"] != str(home):
        notes.append(f"旧主目录为 {meta['source_home']}，本机为 {home}。聊天文件可恢复；应用内保存的旧绝对路径可能影响"
                     "侧栏与附件。要保留原路径，请优先在相同账户短名称的 macOS 用户下恢复。")
    for app in meta.get("apps", {}).values():
        required = app.get("minimum_os", "")
        current = platform.mac_ver()[0]
        if required and current and all(part.isdecimal() for part in required.split(".")) and _osver(current) < _osver(required):
            notes.append(f"{app['name']} 需要 macOS {required} 或以上；本机为 {current}。请先升级系统，或安装支持本机的应用版本。")
        arches = app.get("architectures", [])
        if arches and platform.machine() not in arches:
            notes.append(f"{app['name']} 的原机二进制架构为 {', '.join(arches)}。请为本机安装兼容版本。")
    if meta.get("source_arch") != platform.machine():
        notes.append("两台 Mac 芯片架构不同。CLI、插件或扩展的原生依赖可能需要在新机重新安装。")
    return "\n".join(notes)


def read_or_restore(action,req,home,log):
    image = selected_image(req)
    with open_image(image, req["password"],log) as mount:
        archive = mount / INNER
        manifest = verify_archive(archive, log=log)
        meta = manifest["metadata"]
        if meta.get("profile_version") != 1 or not isinstance(meta.get("history"),dict):
            raise ValueError("迁移映像缺少本版本的聊天盘点信息。")
        payload = {k:archive / "payload" / k for k in manifest["roots"]}
        verified_history = inventory_guard(payload, meta["history"], log)
        image_stage = acceptance.measure(payload, verified_history)
        report = acceptance.report_for_image(meta, acceptance.check_source(meta, image_stage), image_stage)
        history = human_summary(verified_history)
        if meta.get("omissions"):
            history += "\n\n备份时未纳入的附属数据：\n" + "\n".join(meta["omissions"])
        if action == "verify":
            return {"summary": f"备份已通过文件与聊天核验。\n{image}\n\n{history}\n\n" + acceptance.stage_text(report)}
        extra_mapping = project_targets(home, meta, manifest["roots"])
        mapping = targets(home, set(manifest["roots"]) - set(extra_mapping))
        mapping.update(extra_mapping)
        for target in mapping.values():
            if inside(image,target) or inside(Path(__file__), target):
                raise ValueError("映像或迁移助手自身位于将被切换的目录中。请移到移动硬盘或其他位置，再预览恢复。")
        state = state_dir(home)
        plan = preview_restore(archive, mapping, state, log=log, verified_manifest=manifest)
        token = preview_key(archive, mapping)
        if action == "preview":
            extras = meta.get("extra_projects", {})
            lines = [f"待恢复 {len(mapping)} 项，目标卷需约 {gib(plan['required_bytes'])} 空间。", history]
            notes = _machine_note(meta, home)
            if notes:
                lines += [notes]
            lines += ["本次恢复位置（已有内容会移到同卷保留目录）："]
            for key, dest in mapping.items():
                status = "保留现有内容" if key in plan["conflicts"] else "新建"
                lines.append(f"  {status}　{extras.get(key,key)} → {dest}")
            if extras:
                lines.append("主目录内的常见项目位置按相对路径恢复。外置盘等位置的项目存入“文稿/迁入项目”，可按上方映射放回原路径。")
            return {"summary": "\n".join(lines), "preview_token": token}
        if req.get("allow_replace") is not True or not hmac.compare_digest(req.get("preview_token",""), token):
            raise ValueError("备份、目标目录或确认信息已有变化，请重新预览并核对恢复范围。")
        require_idle(mapping)
        report["samples"] = acceptance.sample_chats(payload.get("codex_home"))
        def post_install(installed):
            require_idle(mapping)
            target_history = inventory_guard(installed, meta["history"], log)
            target_stage = acceptance.measure(installed, target_history)
            if target_stage["counts"] != image_stage["counts"]:
                raise ValueError("已安装的会话或附件计数与已核验映像不符，正在回滚。")
            require_idle(mapping)
            return target_stage
        result = restore_archive(archive, mapping, state, allow_replace=True, log=log,
                                 before_commit=lambda: require_idle(mapping), after_install=post_install,
                                 verified_manifest=manifest, acceptance=report)
        apps = [str(p) for key,p in mapping.items() if key in APP_IDS]
        lines = [f"恢复事务 {result['transaction_id']} 已完成。", history]
        if apps:
            lines += ["请从以下位置启动迁入的软件，再用原账号检查最近、早期及归档聊天：", *apps]
        lines += ["请打开“恢复管理 → 迁移验收报告”，逐项检查聊天和附件并保存结果。验收前请保留旧 Mac 和加密映像。"]
        if "codex_cli_package" in mapping:
            lines += ["独立 Codex CLI 入口：", str(mapping["codex_cli_package"] / "bin/codex")]
        if result["backup_paths"]:
            lines += ["原数据保留位置：", _text_paths(result["backup_paths"])]
        if meta.get("extra_projects"):
            lines += ["额外项目的原路径与恢复位置：",
                      *[f"{v} → {mapping[k]}" for k,v in meta["extra_projects"].items() if k in mapping]]
        return {"summary":"\n".join(lines)}


def manage(action,home,log):
    state = state_dir(home)
    records = list_restores(state)
    if action == "status":
        if not records:
            return {"summary":"这台 Mac 还没有恢复记录。", "reports": []}
        lines = []
        for entry in records:
            lines.append(f"{datetime.fromtimestamp(entry['created']):%Y-%m-%d %H:%M}　"
                         f"{acceptance.STATUS_LABELS[entry['status']]}　{entry['transaction_id']}")
            for key in ("backup_paths","preserved_paths"):
                if entry[key]:
                    lines.append(_text_paths(entry[key]))
        return {"summary":"\n".join(lines), "reports": [acceptance.presentation(r) for r in records]}
    relevant = [r for r in records if r["status"] not in ("aborted","undone","committed")]
    if action == "undo":
        if relevant:
            raise ValueError("上次操作中断，请先选择“修复中断事务”。")
        relevant = [r for r in records if r["status"] == "committed"][:1]
    if not relevant:
        return {"summary":"没有可撤销的恢复。" if action=="undo" else "没有需要修复的中断事务。"}
    ids = {k for r in relevant for k in r["targets"]}
    journal_projects = {}
    for record in relevant:
        for key, location in record["targets"].items():
            if key.startswith("project_"):
                dest = project_target_from_journal(home, key, location)
                if key in journal_projects and journal_projects[key] != dest:
                    raise ValueError("不同的中断事务将同一项目定位到不同目录，请核实恢复记录。")
                journal_projects[key] = dest
    mapping = targets(home, ids - set(journal_projects))
    mapping.update(journal_projects)
    if any(inside(Path(__file__), p) for p in mapping.values()):
        raise ValueError("请先把迁移助手移出将切换的目录，例如移到“应用程序”，再重试。")
    require_idle(mapping)
    if action == "recover":
        repaired = recover_pending(mapping,state,log)
        return {"summary":"已处理以下中断事务：\n" + "\n".join(repaired)}
    r = undo_restore(relevant[0]["transaction_id"],mapping,state,log=log)
    return {"summary":"已恢复至迁入之前的状态。撤销时另行保存的数据位于：\n" +
            (_text_paths(r["preserved_paths"]) or "没有需另行保存的项目。")}


def dispatch(action,req,home=None,log=log):
    home = Path.home().resolve() if home is None else Path(home).resolve()
    if action == "scan":
        return scan(req,home,log)
    if action == "backup":
        return backup(req,home,log)
    if action in ("verify","preview","restore"):
        return read_or_restore(action,req,home,log)
    if action in ("undo","recover","status"):
        return manage(action,home,log)
    if action == "save_acceptance":
        save_acceptance_checks(state_dir(home), req.get("transaction_id"), req.get("revision"), req.get("checks"))
        return manage("status", home, log)
    raise ValueError("未知操作。")


if __name__ == "__main__":
    try:
        result = dispatch(sys.argv[1], json.loads(sys.stdin.buffer.readline(2*1024*1024)))
        emit(ok=True, **result)
    except PermissionError as error:
        emit(ok=False, error=f"macOS 拒绝读取或写入：{error.filename}。请检查磁盘权限、文稿访问权限或“系统设置 → 隐私与安全性 → 完全磁盘访问权限”，授权后重试。")
        sys.exit(1)
    except Exception as error:
        emit(ok=False, error=str(error) or type(error).__name__)
        sys.exit(1)

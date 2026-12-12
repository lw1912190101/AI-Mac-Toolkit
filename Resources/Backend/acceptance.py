"""Dated, count-only evidence for local migration acceptance reports."""
import os
from pathlib import Path
from datetime import datetime
import re
import stat
import time

ROOT_NAMES = {
    "codex_home": "Codex", "codex_sqlite": "Codex 外部数据库",
    "ag_app": "Antigravity", "ag_ide": "Antigravity IDE",
    "ag_cli": "Antigravity CLI", "ag_backup": "Antigravity 历史备份",
}
METRICS = {
    "active_logs": "常规会话记录文件（JSONL）", "archived_logs": "归档会话记录文件（JSONL）",
    "active_zst": "常规压缩记录（JSONL.ZST）", "archived_zst": "归档压缩记录（JSONL.ZST）",
    "threads": "会话索引总行数", "archived_threads": "标记为归档的会话索引行",
    "conversation_files": "会话文件（DB / PB）", "summary_rows": "会话摘要索引行", "transcripts": "文字记录文件",
    "attachments": "附件目录中的普通文件", "attachment_rows": "附件索引行",
    "unknown_entries": "未识别的会话目录项",
}
STATUS_LABELS = {"committed": "已完成", "undone": "已撤销", "aborted": "已回滚", "staging": "暂存中",
                 "committing": "切换中", "rolling_back": "回滚中", "undoing": "撤销中"}
CHECK_KEYS = {"recent", "archived", "attachment"}
CHECK_VALUES = {"pending", "passed", "issue", "na"}
ROLLOUT = re.compile(r"rollout-(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})-"
                     r"([a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})\.jsonl(?:\.zst)?", re.I)


def _raise(error):
    raise error


def sample_chats(codex):
    """Suggest records solely from recognizable filenames in the verified image."""
    if codex is None:
        return {}
    suggestions = {}
    for key, dirname in (("recent", "sessions"), ("archived", "archived_sessions")):
        root = Path(codex) / dirname
        if root.is_symlink() or not root.is_dir():
            continue
        best = None
        for _, _, names in os.walk(root, followlinks=False, onerror=_raise):
            for name in names:
                match = ROLLOUT.fullmatch(name)
                if match is None:
                    continue
                try:
                    when = datetime.strptime(match[1], "%Y-%m-%dT%H-%M-%S")
                except ValueError:
                    continue
                candidate = (when, match[2][-8:])
                if best is None or candidate > best:
                    best = candidate
        if best:
            suggestions[key] = f"Codex 映像记录 · 文件名时间 {best[0]:%Y-%m-%d %H:%M:%S} · 会话标识末八位 {best[1]}"
    return suggestions


def _attachment_count(root, key):
    """Count regular files in explicitly named attachment stores; never follow links."""
    candidates = [root / "attachments"]
    if key.startswith("ag_"):
        brain = root / "brain"
        if brain.exists() and not brain.is_symlink() and brain.is_dir():
            candidates.extend(p / "attachments" for p in brain.iterdir()
                              if not p.is_symlink() and p.is_dir())
    count = None
    for candidate in candidates:
        try:
            mode = candidate.lstat().st_mode
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(mode):
            continue
        count = count or 0
        for path, _, files in os.walk(candidate, followlinks=False, onerror=_raise):
            count += sum(stat.S_ISREG((Path(path) / name).lstat().st_mode) for name in files)
    return count


def measure(paths, history):
    data = {}
    for key, entry in history.items():
        metrics = {}
        if "sessions" in entry:
            metrics["active_logs"] = entry["sessions"]["files"]["count"]
            metrics["archived_logs"] = entry["archived_sessions"]["files"]["count"]
            for folder, metric in (("sessions", "active_zst"), ("archived_sessions", "archived_zst")):
                if "compressed" in entry[folder]:
                    metrics[metric] = entry[folder]["compressed"]["files"]["count"]
        if "conversations" in entry:
            metrics["conversation_files"] = entry["conversations"]["files"]["count"]
            metrics["transcripts"] = entry["transcripts"]["count"]
            summaries = [db["tables"]["conversation_summaries"]["rows"] for db in entry["databases"].values()
                         if "conversation_summaries" in db["tables"]]
            if summaries:
                metrics["summary_rows"] = sum(summaries)
            if entry["other_conversation_entries"]["count"]:
                metrics["unknown_entries"] = entry["other_conversation_entries"]["count"]
        if key != "codex_sqlite":
            attachments = _attachment_count(Path(paths[key]), key)
            if attachments is not None:
                metrics["attachments"] = attachments
        thread_tables = [db["tables"]["threads"] for db in entry["databases"].values() if "threads" in db["tables"]]
        if thread_tables:
            metrics["threads"] = sum(table["rows"] for table in thread_tables)
            if all("archived_rows" in table for table in thread_tables):
                metrics["archived_threads"] = sum(table["archived_rows"] for table in thread_tables)
        rows = [db["tables"]["thread_attachments"]["rows"] for db in entry["databases"].values()
                if "thread_attachments" in db["tables"]]
        if rows:
            metrics["attachment_rows"] = sum(rows)
        data[key] = metrics
    return {"at": time.time(), "counts": data}


def check_source(meta, image):
    source = meta.get("source_evidence")
    if source is None or (isinstance(source, dict) and source.get("version") != 1):
        return None
    if not isinstance(source, dict) or not isinstance(source.get("stage"), dict):
        raise ValueError("源机验收记录格式无效。")
    stage = source["stage"]
    if type(stage.get("at")) not in (float, int) or not 0 < stage["at"] < 253402300800:
        raise ValueError("源机验收记录时间无效。")
    counts = stage.get("counts")
    expected = image["counts"]
    if "sessions" in meta.get("history", {}).get("codex_home", {}) and "compressed" not in meta["history"]["codex_home"]["sessions"]:
        expected = {key: dict(row) for key, row in expected.items()}
        for metric in ("active_zst", "archived_zst"):
            expected["codex_home"].pop(metric, None)
    if counts != expected or any(type(n) is not int for row in counts.values() for n in row.values()):
        raise ValueError("映像中的可识别记录或附件数量与源机盘点不一致。")
    return {"at": stage["at"], "counts": counts}


def report_for_image(meta, source, image):
    return {"version": 1, "source": source, "image": image,
            "omissions": len(meta.get("omissions", [])),
            "sockets": sum(len(paths) for paths in meta.get("skipped_sockets", {}).values()),
            "revision": 0, "checks": {}}


def rows(report):
    result = []
    for key, app in ROOT_NAMES.items():
        stages = [(report.get(stage) or {}).get("counts", {}).get(key, {})
                  for stage in ("source", "image", "target")]
        if not any(stages):
            continue
        for metric, label in METRICS.items():
            counts = [data.get(metric) for data in stages]
            if any(value is not None for value in counts):
                result.append(dict(app=app, label=label, source=counts[0], image=counts[1], target=counts[2]))
    return result


def coverage(report):
    notes = []
    if report.get("quick"):
        notes.append("快速恢复未执行逐文件内容校验和聊天盘点。请在原应用中抽查聊天、附件和项目。")
        notes.extend((report.get("target") or {}).get("path_notes", []))
        if report["omissions"] or report["sockets"]:
            notes.append(f"备份略过 {report['omissions']} 项受限数据和 {report['sockets']} 个运行时套接字。")
        return notes
    if not report.get("source"):
        notes.append("此映像未保存独立的源机计数。旧版在加密映像内核验聊天清单，不能据此补填源机一栏。")
    data = report["image"]["counts"]
    if "active_zst" in data.get("codex_home", {}) and report.get("source") and "active_zst" not in report["source"]["counts"].get("codex_home", {}):
        notes.append("旧版备份未单列压缩记录，压缩文件数从映像开始核对。")
    notes.extend((report.get("target") or {}).get("path_notes", []))
    if any(key.startswith("ag_") for key in data):
        notes.append("Antigravity 会话文件无法可靠区分常规与归档状态。")
    if any("threads" in metrics or "summary_rows" in metrics or "attachment_rows" in metrics for metrics in data.values()):
        notes.append("索引行数按各目录内已识别的数据库合计。同一会话可出现在不同数据库，行数与文件数不可相加。")
    no_store = [ROOT_NAMES[key] for key, metrics in data.items() if key != "codex_sqlite" and "attachments" not in metrics]
    if no_store:
        notes.append("、".join(no_store) + " 未找到可识别的附件目录，附件文件数未知。")
    notes.append("仅统计已识别的本地会话记录、附件目录普通文件及附件索引行。云端、内嵌及外链附件需打开原应用检查。")
    if report["omissions"] or report["sockets"]:
        notes.append(f"备份略过 {report['omissions']} 项受限数据和 {report['sockets']} 个运行时套接字。")
    return notes


def stage_text(report):
    parts = ["源机 / 已核验映像（文件或索引行数）"]
    for row in rows(report):
        origin = row["source"] if row["source"] is not None else "—"
        parts.append(f"{row['app']} · {row['label']}　{origin} / {row['image']}")
    return "\n".join(parts + coverage(report))


def presentation(record):
    report = record.get("acceptance")
    result = {"id": record["transaction_id"], "created": record["created"],
              "status": STATUS_LABELS[record["status"]], "editable": False,
              "rows": [], "notes": [], "checks": {}, "samples": {}, "revision": 0}
    if not report:
        result["notes"] = ["此旧版事务未保存验收报告。可以用“核验备份”查看映像，当前目标数据没有可引用的分项验收记录。"]
        return result
    result.update(rows=rows(report), notes=coverage(report), revision=report["revision"], samples=report.get("samples", {}),
                  checks=report["checks"], saved=report.get("saved"), source=(report["source"] or {}).get("at"),
                  image=report["image"]["at"], target=(report.get("target") or {}).get("at"))
    result["editable"] = record["status"] == "committed" and bool(report.get("target")) and not record.get("superseded")
    if record.get("superseded"):
        result["notes"].append("更新的恢复事务涉及相同目标。此报告只记录当时的验收结果。")
    if not report.get("target"):
        result["notes"].append("本次事务未记录通过核验的目标数据。")
    if record["status"] in {"undone", "aborted", "rolling_back", "undoing"}:
        result["notes"].append("撤销或回滚后，当时的目标计数及手动结果仅作为历史记录。")
    return result

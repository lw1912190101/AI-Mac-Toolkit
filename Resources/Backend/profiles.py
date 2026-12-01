"""Trusted local mappings and a metadata-only inventory of the selected files."""
import errno
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import sqlite3
import stat
import subprocess
import unicodedata
import urllib.parse

from history_check import HistoryError, _offline_database


APP_IDS = {
    "bundle_codex": ("com.openai.codex", "Codex.app"),
    "bundle_codex_chatgpt": ("com.openai.codex", "ChatGPT.app"),
    "bundle_ag": ("com.google.antigravity", "Antigravity.app"),
    "bundle_ag_ide": ("com.google.antigravity-ide", "Antigravity IDE.app"),
    "bundle_cua": ("com.openai.sky.CUAService", "Codex Computer Use.app"),
}

PATHS = {
    "ag_app": ".gemini/antigravity", "ag_ide": ".gemini/antigravity-ide",
    "ag_cli": ".gemini/antigravity-cli", "ag_backup": ".gemini/antigravity-backup",
    "ag_config": ".gemini/config", "gemini_settings": ".gemini/settings.json",
    "gemini_tasks": ".gemini/tasks", "gemini_users": ".gemini/users",
    "gemini_sandbox": ".gemini/sandbox", "gemini_rules": ".gemini/GEMINI.md",
    "ag_extensions": ".antigravity", "ag_ide_extensions": ".antigravity-ide",
    "agents": ".agents", "codex_projects": "Documents/Codex",
    "codex_profile": "Library/Application Support/Codex",
    "codex_support": "Library/Application Support/OpenAI/Codex",
    "codex_updater": "Library/Application Support/com.openai.codex",
    "ag_profile": "Library/Application Support/Antigravity",
    "ag_ide_profile": "Library/Application Support/Antigravity IDE",
    "ag_dash_ide_profile": "Library/Application Support/antigravity-ide",
    "codex_notifications": "Library/Group Containers/2DC432GLL2.com.openai.codex.notifications",
    "cua_group": "Library/Group Containers/2DC432GLL2.com.openai.sky.CUAService",
}
for suffix, product in [("codex", "com.openai.codex"), ("ag","com.google.antigravity"),
                        ("ag_ide","com.google.antigravity-ide"),
                        ("cua","com.openai.sky.CUAService"),
                        ("cua_cli","com.openai.sky.CUAService.cli")]:
    for key, base, ext in [("preferences","Preferences",".plist"), ("http","HTTPStorages",""),
                           ("cookies","HTTPStorages",".binarycookies"), ("webkit","WebKit",""),
                           ("state","Saved Application State",".savedState")]:
        PATHS[suffix + "_" + key] = "Library/" + base + "/" + product + ext

PROJECT_ID = re.compile(r"project_[0-9a-f]{16}\Z")


def state_dir(home):
    return home / "Library/Application Support/LocalChatMigration/Transactions"


def keypath(path):
    return tuple(unicodedata.normalize("NFD", p).casefold() for p in Path(path).resolve().parts)


def inside(path, ancestor):
    a, b = keypath(path), keypath(ancestor)
    return a[:len(b)] == b


def _configured_path(value, home):
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f"自定义数据目录必须是绝对路径：{value}")
    path = path.resolve()
    if path in (Path("/"), home, home.parent) or inside(home, path):
        raise ValueError(f"自定义数据根过于宽泛：{path}")
    return path


def datamap(home):
    roots = {k: home / sub for k, sub in PATHS.items()}
    # Match the on-disk casing on both case-sensitive and case-insensitive volumes.
    for name, aliases in [("ag_profile", ["antigravity", "Antigravity"]),
                          ("ag_ide_profile", ["Antigravity IDE", "antigravity ide"])]:
        parent = home / "Library/Application Support"
        for alias in aliases:
            if (parent / alias).exists():
                roots[name] = parent / alias
                break
    cx = _configured_path(os.environ.get("CODEX_HOME", home / ".codex"), home)
    roots["codex_home"] = cx
    sqlite_dir = os.environ.get("CODEX_SQLITE_HOME")
    if not sqlite_dir and (cx / "config.toml").is_file():
        import tomllib
        with (cx / "config.toml").open("rb") as f:
            sqlite_dir = tomllib.load(f).get("sqlite_home")
    if sqlite_dir:
        db = _configured_path(sqlite_dir, home)
        if not inside(db, cx):
            roots["codex_sqlite"] = db
    return roots


def _installed(home):
    result, info = {}, {}
    for directory in (home / "Applications", Path("/Applications")):
        for key, (ident, filename) in APP_IDS.items():
            path = directory / filename
            if key in result or not path.is_dir():
                continue
            with (path / "Contents/Info.plist").open("rb") as f:
                p = plistlib.load(f)
            if p.get("CFBundleIdentifier") != ident:
                continue
            result[key] = path.resolve()
            binary = path / "Contents/MacOS" / p.get("CFBundleExecutable", "")
            # /usr/bin/file is installed with macOS. lipo may prompt for developer tools.
            desc = subprocess.run(["/usr/bin/file", "-b", str(binary)], capture_output=True,
                                  text=True, check=True).stdout
            info[key] = {"name": filename, "version": str(p.get("CFBundleShortVersionString", "?")),
                         "architectures": [x for x in ("x86_64", "arm64") if x in desc],
                         "minimum_os": str(p.get("LSMinimumSystemVersion", ""))}
    portable_cli = home / "Library/Application Support/Codex CLI/standalone"
    packages = [portable_cli]
    for prefix in (Path("/opt/homebrew"), Path("/usr/local")):
        launcher = prefix / "bin/codex"
        if launcher.is_file():
            binary = launcher.resolve()
            package = binary.parent.parent
            if package.parent == prefix / "Caskroom/codex" and binary == package / "bin/codex":
                packages.append(package)
    for package in packages:
        if not (package / "bin/codex").is_file() or not (package / "codex-package.json").is_file():
            continue
        binary = package / "bin/codex"
        desc = subprocess.run(["/usr/bin/file", "-b", str(binary)], capture_output=True,
                              text=True, check=True).stdout
        result["codex_cli_package"] = package
        info["codex_cli_package"] = {"name":"Codex CLI", "version":package.name if package != portable_cli else "",
                                     "architectures":[a for a in ("arm64","x86_64") if a in desc],
                                     "minimum_os":""}
        break
    return result, info


OPTIONAL_GROUPS = {"codex_notifications": "Codex 通知扩展", "cua_group": "Codex 电脑使用辅助程序"}


def sources(home, projects, *, omissions=None):
    sources = {}
    for key, path in datamap(home).items():
        try:
            path.lstat()
            if key in OPTIONAL_GROUPS:
                with os.scandir(path) as children:
                    next(children, None)
        except FileNotFoundError:
            continue
        except OSError as exc:
            if key not in OPTIONAL_GROUPS or exc.errno not in (errno.EACCES, errno.EPERM):
                raise
            if omissions is not None:
                omissions.append(f"macOS 限制访问，已略过{OPTIONAL_GROUPS[key]}的应用组目录："
                                 f"{path}。如需包含，请授予迁移助手完全磁盘访问权限后重新扫描。")
            continue
        sources[key] = path
    apps, versions = _installed(home)
    sources.update(apps)
    if not any(k in sources for k in ("codex_home","ag_app","ag_ide","ag_cli","ag_backup")):
        raise ValueError("没有找到可识别的本地聊天数据。请检查当前 macOS 用户与自定义 CODEX_HOME。")
    if not isinstance(projects, list) or len(projects) > 256:
        raise ValueError("额外项目文件夹数量无效。")
    extras = {}
    for value in sorted(set(projects)):
        path = Path(value).expanduser().resolve(strict=True)
        if not path.is_dir() or path == Path("/") or inside(home,path):
            raise ValueError(f"请选择具体项目文件夹：{path}")
        if any(inside(path, existing) for existing in sources.values()):
            continue
        if any(inside(existing,path) for existing in sources.values()):
            raise ValueError(f"此文件夹包含其他已选数据，请改选具体项目：{path}")
        if inside(state_dir(home), path) or inside(path, state_dir(home)):
            raise ValueError("额外项目与迁移助手事务目录重叠。")
        key = "project_" + hashlib.sha256(os.fsencode(path)).hexdigest()[:16]
        sources[key] = path
        extras[key] = str(path)
    # Refuse unintended overlapping or dangling roots. A configured top-level
    # symlink is followed only as an explicitly identified data root.
    result = {}
    for key, p in sources.items():
        real = p.resolve(strict=True)
        for other in result.values():
            if inside(real, other) or inside(other, real):
                raise ValueError(f"检测到重叠的数据目录：{real} 与 {other}。请检查自定义目录。")
        result[key] = real
    return result, versions, extras


def targets(home, root_ids):
    result = datamap(home)
    result["codex_cli_package"] = home / "Library/Application Support/Codex CLI/standalone"
    result.update({key: home / "Applications" / name for key, (_,name) in APP_IDS.items()})
    for key in root_ids:
        if key not in result:
            if key == "codex_sqlite":
                raise ValueError("源机使用独立 SQLite 目录。请先在新机设置相应 CODEX_SQLITE_HOME，再重开迁移助手。")
            raise ValueError(f"不支持的恢复项目：{key!r}")
    # A configured data-home symlink is resolved in datamap. For other roots
    # keep the standard path: the transaction preserves an existing symlink.
    return {k: result[k] for k in root_ids}


def sync_required(roots):
    """Check same-user process executable names, never inspect command arguments."""
    proc = subprocess.run(["/bin/ps","-U",str(os.getuid()),"-o","comm="],
                          capture_output=True, text=True, check=True)
    found = set()
    apps = {name.casefold() for _, name in APP_IDS.values()}
    native = {"codex", "agy", "antigravity", "antigravity-ide", "antigravity-cli",
              "codex-app-server", "skycomputeruseservice"}
    needles = [str(p).lower().rstrip("/") + "/" for k,p in roots.items()
               if k in ("codex_home","ag_app","ag_ide","ag_cli","codex_profile")]
    for raw in proc.stdout.splitlines():
        line = raw.strip()
        parts = Path(line).parts
        tail = Path(line).name.lower()
        if tail in native or any(part.casefold() in apps for part in parts) or any(
                line.lower().startswith(prefix) for prefix in needles):
            found.add(Path(line).name)
    return sorted(found)


def require_idle(roots):
    running = sync_required(roots)
    if running:
        raise ValueError("请先用 ⌘Q 退出 Codex（本机可能显示 ChatGPT）、Antigravity 和 IDE，并关闭相关 CLI 会话。"
                         "仍检测到：" + "、".join(running) + "。若 Codex 守护进程独立运行，可在终端执行 "
                         "codex app-server daemon stop 后重试。")


def size_of(path):
    size = entries = 0
    todo = [path]
    while todo:
        p = todo.pop()
        info = p.lstat()
        entries += 1
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(p) as children:
                todo.extend(Path(child.path) for child in children)
        elif stat.S_ISREG(info.st_mode):
            size += info.st_size
    return size, entries


def _family_stamp(path):
    result = []
    for suffix in ("", "-wal", "-journal"):
        member = path.with_name(path.name + suffix)
        try:
            st = member.lstat()
        except FileNotFoundError:
            result.append(None)
        else:
            result.append((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    return result


def _path_rows(db, sql):
    """Read only path columns. Discard results if a running app changed its DB during the read."""
    if db.is_symlink() or not db.is_file():
        return []
    for _ in range(2):
        try:
            before = _family_stamp(db)
            with _offline_database(db) as conn:
                rows = [row[0] for row in conn.execute(sql)]
            if before == _family_stamp(db):
                return rows
        except (HistoryError, OSError, sqlite3.Error):
            continue
    return []


def _workspace_paths(raw):
    if not isinstance(raw, (str, bytes)) or not raw:
        return []
    try:
        items = json.loads(raw)
    except (ValueError, UnicodeError):
        return []
    if not isinstance(items, list):
        return []
    paths = []
    for item in items:
        if not isinstance(item, str):
            continue
        if item.startswith("/"):
            paths.append(Path(item))
            continue
        try:
            uri = urllib.parse.urlsplit(item)
            if uri.scheme == "file" and uri.netloc in ("", "localhost"):
                paths.append(Path(urllib.parse.unquote(uri.path)))
        except (ValueError, UnicodeError):
            continue
    return paths


def known_projects(roots, home=None):
    """Suggest reachable local workspaces. Apps may be active while their metadata is scanned."""
    home = Path.home().resolve() if home is None else Path(home).resolve()
    candidates = set()
    codex = roots.get("codex_sqlite", roots.get("codex_home"))
    if codex:
        for db in sorted(codex.glob("state*.sqlite")):
            for cwd in _path_rows(db, "SELECT DISTINCT cwd FROM threads WHERE cwd IS NOT NULL"):
                if isinstance(cwd, str) and cwd.startswith("/"):
                    candidates.add(Path(cwd))
    for key in ("ag_app", "ag_ide", "ag_cli", "ag_backup"):
        if key in roots:
            db = roots[key] / "conversation_summaries.db"
            for value in _path_rows(db, "SELECT DISTINCT workspace_uris FROM conversation_summaries"):
                candidates.update(_workspace_paths(value))

    # Standard top-level home folders are too broad to suggest as a single project.
    broad = {home, *(home / name for name in ("Desktop", "Documents", "Downloads", "Pictures",
                                               "Movies", "Music", "Library", "Applications", "Public"))}
    ignore = [home / "Library", home / ".Trash", home / ".cache", state_dir(home)]
    root_keys = [keypath(path) for path in roots.values()]
    suggestions = set()
    for raw in candidates:
        try:
            path = raw.resolve(strict=True)
            own = path.is_relative_to(home)
            external = len(path.parts) >= 4 and path.parts[1] == "Volumes"
            if not (own or external) or path in broad or not path.is_dir():
                continue
            if any(path.is_relative_to(skip) for skip in ignore):
                continue
            key = keypath(path)
            if any(key[:len(other)] == other or other[:len(key)] == key for other in root_keys):
                continue
            suggestions.add(str(path))
        except (OSError, RuntimeError, ValueError):
            continue
    return sorted(suggestions, key=lambda p: (not Path(p).is_relative_to(home), p))

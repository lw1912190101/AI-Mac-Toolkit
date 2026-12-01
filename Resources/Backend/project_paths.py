"""Map user-selected projects to bounded, previewable destinations on this Mac."""

import hashlib
import os
from pathlib import Path
import re
import stat
import unicodedata


_PROJECT = re.compile(r"project_([0-9a-f]{16})\Z")
_MIRROR = {"documents", "desktop", "projects", "developer", "code", "src"}
_CONTAINERS = _MIRROR | {"downloads", "library", "applications", "movies", "music",
                         "pictures", "public", "sites"}
_IMPORTED = "迁入项目"
_BIDI = set("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _key(part):
    return unicodedata.normalize("NFD", part).casefold()


def _absolute(value, label):
    if not isinstance(value, (str, Path)):
        raise ValueError(f"{label}格式无效。")
    raw = str(value)
    path = Path(raw)
    if (not path.is_absolute() or path.anchor != "/" or str(path) != raw
            or ".." in path.parts or any(unicodedata.category(c) in ("Cc", "Cs")
                                         or c in _BIDI for c in raw)):
        raise ValueError(f"{label}必须是可辨认的规范绝对路径。")
    return path


def _overlap(a, b):
    a = tuple(_key(part) for part in a.parts)
    b = tuple(_key(part) for part in b.parts)
    return a[:len(b)] == b or b[:len(a)] == a


def _is_reserved(relative):
    parts = tuple(_key(part) for part in relative.parts)
    return parts[:2] == ("documents", "codex")


def _basename_for_import(name):
    visible = name.lstrip(".").strip() or "项目"
    # Leave space below NAME_MAX for the separator and the 16-digit hash.
    encoded = unicodedata.normalize("NFD", visible).encode("utf-8")
    if len(encoded) <= 230:
        return visible
    return unicodedata.normalize("NFC", encoded[:230].decode("utf-8", "ignore"))


def _check_parents(home, target):
    relative = target.relative_to(home)
    parent = home
    for part in relative.parts[:-1]:
        parent = parent / part
        try:
            mode = parent.lstat().st_mode
        except FileNotFoundError:
            break
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise ValueError(f"项目恢复位置的上级不是普通目录，请核实：{parent}")


def project_target_from_journal(home, id, path):
    """Validate a target recorded in this user's local, private restore journal."""
    match = _PROJECT.fullmatch(id) if isinstance(id, str) else None
    if not match:
        raise ValueError("额外项目编号无效。")
    home = _absolute(home, "本机主目录").resolve(strict=True)
    target = _absolute(path, "额外项目目标")
    if home == Path("/") or not home.is_dir() or not target.is_relative_to(home):
        raise ValueError("额外项目目标必须位于本机用户的主目录下。")
    relative = target.relative_to(home)
    parts = relative.parts
    if (len(parts) < 2 or _key(parts[0]) not in _MIRROR or
            any(p.startswith(".") for p in parts) or _is_reserved(relative)):
        raise ValueError(f"额外项目目标指向保留位置或超出允许的项目目录：{target}")
    if _key(parts[0]) == "documents" and _key(parts[1]) == _key(_IMPORTED):
        suffix = "-" + match.group(1)
        if len(parts) != 3 or not parts[2].endswith(suffix) or len(parts[2]) <= len(suffix):
            raise ValueError("迁入项目的目录名称与本机事务编号不符。")
    _check_parents(home, target)
    return target


def project_targets(home, metadata, root_ids):
    """Return only extra-project mappings. Never resolve old paths on the new Mac."""
    home = _absolute(home, "本机主目录").resolve(strict=True)
    ids = set(root_ids)
    project_ids = {name for name in ids if isinstance(name, str) and name.startswith("project_")}
    extras = metadata.get("extra_projects", {})
    if (not isinstance(extras, dict) or set(extras) != project_ids
            or any(not _PROJECT.fullmatch(name) for name in project_ids)):
        raise ValueError("迁移清单中的额外项目与数据项目编号不一致。")
    if not project_ids:
        return {}
    old_home = _absolute(metadata.get("source_home"), "旧机主目录")
    if old_home == Path("/"):
        raise ValueError("旧机主目录无效。")
    listed = metadata.get("source_paths")
    if listed is not None and not isinstance(listed, dict):
        raise ValueError("源路径清单无效。")
    result = {}
    old_paths = [_absolute(raw, "已选数据原路径") for k, raw in (listed or {}).items()
                 if k in ids and k not in project_ids]
    for name in sorted(project_ids):
        old = _absolute(extras[name], "额外项目原路径")
        digest = hashlib.sha256(os.fsencode(old)).hexdigest()[:16]
        if name != "project_" + digest or (listed is not None and listed.get(name) != str(old)):
            raise ValueError("额外项目编号或源路径未通过一致性检查。")
        old_parts = tuple(_key(part) for part in old.parts)
        home_parts = tuple(_key(part) for part in old_home.parts)
        if (home_parts[:len(old_parts)] == old_parts
                or old_parts == ("/", "volumes")
                or old_parts[:-1] in (("/", "volumes"), ("/", "users"))):
            raise ValueError(f"额外项目不能选择用户主目录、整卷或它们的上级：{old}")
        if any(_overlap(old, other) for other in old_paths):
            raise ValueError("原机项目路径互相包含或重复。")
        old_paths.append(old)
        relative = old.relative_to(old_home) if old.is_relative_to(old_home) else None
        target = home / "Documents" / _IMPORTED / (_basename_for_import(old.name) + "-" + digest)
        if relative is not None:
            parts = relative.parts
            if (len(parts) == 1 and _key(parts[0]) in _CONTAINERS) or _is_reserved(relative):
                raise ValueError(f"额外项目指向原机的保留目录：{old}")
            import_area = (_key(parts[0]) == "documents" and len(parts) >= 2
                           and _key(parts[1]) == _key(_IMPORTED))
            if import_area and len(parts) == 2:
                raise ValueError(f"请选择具体的迁入项目：{old}")
            if (_key(parts[0]) in _MIRROR and not import_area
                    and not any(part.startswith(".") for part in parts)):
                target = home / relative
        target = project_target_from_journal(home, name, target)
        if any(_overlap(target, other) for other in result.values()):
            raise ValueError("本机项目恢复位置互相包含或重复。")
        result[name] = target
    return result

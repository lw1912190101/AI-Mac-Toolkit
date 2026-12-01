"""Single-file, password-protected macOS migration images."""

from contextlib import contextmanager
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import tempfile
import time

from archive_engine import ArchiveError, _publish, verify_archive


INNER = "Archive.macmigration"
_MIB = 1024 * 1024
_HDI = "/usr/bin/hdiutil"


class ImageError(ArchiveError):
    pass


def _password_bytes(password):
    if not isinstance(password, str) or not password or "\0" in password:
        raise ImageError("请输入非空的磁盘映像密码。")
    # hdiutil reads a NUL-terminated phrase from its standard input.
    return password.encode("utf-8") + b"\0"


def _run(arguments, input_bytes=b""):
    result = subprocess.run([_HDI, *map(str, arguments)], input=input_bytes,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        lines = result.stderr.decode("utf-8", "replace").strip().splitlines()
        detail = "\n".join(line for line in lines if "WARNING:" not in line)
        raise ImageError(f"macOS 磁盘映像操作失败（{arguments[0]}）：{detail[-900:]}")
    return result.stdout


def _plist(arguments, input_bytes=b""):
    raw = _run(arguments, input_bytes)
    try:
        value = plistlib.loads(raw)
        if isinstance(value, dict):
            return value
    except (plistlib.InvalidFileException, ValueError):
        pass
    raise ImageError("无法识别 macOS 返回的磁盘映像信息。")


def _attachments(image):
    records = _plist(["info", "-plist"]).get("images")
    if not isinstance(records, list):
        raise ImageError("无法确认磁盘映像当前的挂载状态。")
    result = []
    for record in records:
        image_path = record.get("image-path")
        if isinstance(image_path, str) and os.path.isabs(image_path):
            if Path(image_path).resolve() == image:
                result.append(record)
    return result


def _mounts(records):
    return [Path(entity["mount-point"]).resolve()
            for record in records for entity in record.get("system-entities", [])
            if isinstance(entity.get("mount-point"), str)]


def _detach_owned(image, mount, writable):
    if not os.path.ismount(mount):
        return
    for attempt in range(3):
        if mount not in _mounts(_attachments(image)):
            raise ImageError(f"无法确认挂载点归属，请在磁盘工具中检查：{mount}")
        try:
            _run(["detach", mount])
            return
        except ImageError:
            if not os.path.ismount(mount):
                return
            if attempt < 2:
                time.sleep(0.7)
    # The user's existing mounts are never selected for forced detachment.
    if mount not in _mounts(_attachments(image)):
        raise ImageError(f"无法确认挂载点归属，请在磁盘工具中检查：{mount}")
    _run(["detach", "-force", mount])
    if writable:
        raise ImageError("加密卷繁忙，未能正常卸载。本次备份未提交，请关闭占用程序后重试。")


def _validate_image(image, phrase):
    if not stat.S_ISREG(image.lstat().st_mode):
        raise ImageError("请选择真实的单文件加密磁盘映像。")
    if _plist(["isencrypted", image, "-plist"]).get("encrypted") is not True:
        raise ImageError("所选映像没有启用加密。")
    info = _plist(["imageinfo", "-stdinpass", "-plist", image], phrase)
    if info.get("Format") != "SPRS" or info.get("Properties", {}).get("Encrypted") is not True:
        raise ImageError("所选文件不是受支持的加密稀疏磁盘映像。")


@contextmanager
def _mounted(image, phrase, readonly):
    _validate_image(image, phrase)
    if _attachments(image):
        raise ImageError("此磁盘映像已经挂载。请先在访达或磁盘工具中推出它。")
    # The private parent remains in place even if hdiutil removes the mountpoint.
    parent = Path(tempfile.mkdtemp(prefix="MacChatMigration-", dir="/private/tmp"))
    mount = parent / "volume"
    # DiskImages on some macOS versions recognizes an encrypted image at a
    # Unicode path but fails to mount its APFS volume. An ASCII alias in our
    # private temporary folder also works for read-only external media.
    alias = parent / "image.sparseimage"
    alias.symlink_to(image)
    mount.mkdir(mode=0o700)
    try:
        response = _plist(["attach", "-readonly" if readonly else "-readwrite",
                           "-stdinpass", "-plist", "-nobrowse", "-noautoopen",
                           "-owners", "off", "-mountpoint", mount, alias], phrase)
        if (_mounts([response]) != [mount] or _mounts(_attachments(image)) != [mount]
                or not os.path.ismount(mount)):
            raise ImageError("映像没有在本工具的专用位置挂载为单个卷。")
        entities = response.get("system-entities", [])
        mounted_entity = next(entity for entity in entities if entity.get("mount-point"))
        # Some older releases omit volume-kind. Ask the OS for its filesystem.
        kind = mounted_entity.get("volume-kind")
        if not kind:
            fs = subprocess.check_output(["/usr/sbin/diskutil", "info", "-plist", str(mount)])
            kind = plistlib.loads(fs).get("FilesystemType", "")
        if kind.lower() != "apfs":
            raise ImageError("所选映像的文件系统不是 APFS。")
        if bool(os.statvfs(mount).f_flag & os.ST_RDONLY) != readonly:
            raise ImageError("磁盘映像的实际读写模式与请求不符。")
        yield mount
    finally:
        try:
            _detach_owned(image, mount, writable=not readonly)
        finally:
            # Never recurse into a directory that might still be mounted.
            if not os.path.ismount(mount):
                if mount.exists():
                    mount.rmdir()
                alias.unlink()
                parent.rmdir()


@contextmanager
def open_image(source, password, log=print):
    """Open a selected encrypted image read-only under a private mountpoint."""
    image = Path(source).absolute()
    if image.is_symlink():
        raise ImageError("请选择原始磁盘映像文件。")
    image = image.resolve(strict=True)
    phrase = _password_bytes(password)
    log("以只读模式打开加密迁移包")
    with _mounted(image, phrase, readonly=True) as mount:
        yield mount


@contextmanager
def new_image(destination, logical_bytes, password, log=print):
    """Publish a new encrypted image after reopening and checking its archive."""
    destination = Path(destination).absolute()
    if destination.suffix.lower() != ".sparseimage":
        raise ImageError("加密迁移包的文件名需要以 .sparseimage 结尾。")
    if os.path.lexists(destination):
        raise ImageError(f"目标文件已经存在：{destination}")
    if type(logical_bytes) is not int or logical_bytes < 0:
        raise ImageError("源数据大小无效。")
    phrase = _password_bytes(password)
    stage = Path(tempfile.mkdtemp(prefix=".migration-image-", dir=destination.parent)).resolve()
    image = stage / "backup.sparseimage"
    # Sparse capacity is a ceiling. The backing file only grows as data is
    # written. Leave room for filesystem metadata and numerous small files.
    capacity_mib = 8192 + (logical_bytes * 2 + _MIB - 1) // _MIB
    try:
        log("创建 AES-256 加密的 APFS 磁盘映像")
        _run(["create", "-type", "SPARSE", "-size", f"{capacity_mib}m",
              "-fs", "Case-sensitive APFS", "-volname", "Mac Chat Migration", "-nospotlight",
              "-encryption", "AES-256", "-stdinpass", image], phrase)
        image.chmod(0o600)
        with _mounted(image, phrase, readonly=False) as mount:
            yield mount
        log("重新以只读模式打开映像，复核写入的迁移包")
        with _mounted(image, phrase, readonly=True) as mount:
            verify_archive(mount / INNER, log=log)
        _publish(image, destination)
    finally:
        # An unexpected unmount failure must never unlink a mounted backing file.
        if image.exists() and not _attachments(image):
            image.unlink()
        if not image.exists():
            stage.rmdir()

# SPDX-License-Identifier: GPL-3.0-only
"""Windows 文件布局。所有操作都以当前用户身份执行。"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path


# adb.exe 会启动寿命长于 GUI 的 adb server。不能直接从一次性的 _MEIPASS 目录运行它。
ADB_FILES = ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt", "source.properties")


def user_root() -> Path:
    local = os.environ.get("LOCALAPPDATA", "").strip().strip('"')
    if local and Path(local).is_absolute():
        return Path(local) / "BatteryScope Ultra"
    return Path.home() / "AppData" / "Local" / "BatteryScope Ultra"


def _writable(directory: Path) -> bool:
    """os.access 在 Win32 无法可靠反映 ACL 和只读介质，用自动删除的临时文件测试。"""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=directory):
            return True
    except OSError:
        return False


def _copy_missing(src: Path, dst: Path) -> None:
    if dst.exists() or not src.is_file():
        return
    # 旧数据只读复制，不带入只读属性；并发启动也不能覆盖其他实例已写入的目标。
    with tempfile.TemporaryDirectory(dir=dst.parent) as folder:
        temp = Path(folder) / dst.name
        shutil.copyfile(src, temp)
        try:
            if os.name == "nt":
                temp.rename(dst)
            else:
                os.link(temp, dst)
        except FileExistsError:
            pass


def data_directory(portable: Path) -> tuple[Path, str]:
    if _writable(portable):
        return portable, ""
    local = user_root() / "data"
    if not _writable(local):
        return local, "程序目录和当前用户目录均不可写，无法保存配置和历史。"
    errors = []
    for name in ("config.json", "history.csv", "history_devices.json"):
        try:
            _copy_missing(portable / name, local / name)
        except OSError:
            errors.append(name)
    if errors:
        return local, "已切换至用户目录，未能复制 " + "、".join(errors)
    return local, "程序目录不可写，已切换至当前用户目录。"


def _digest(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.digest()


def stage_adb(bundle: Path, cache: Path) -> Path:
    """按内容分版本安装，复用完好的文件，修复不完整的缓存。

    先发布依赖，最后发布 adb.exe。整个过程不接触已有的系统 SDK 或其他版本。
    """
    hashes = {name: _digest(bundle / name) for name in ADB_FILES}
    version = hashlib.sha256(b"".join(hashes.values())).hexdigest()[:16]
    directory = cache / version
    directory.mkdir(parents=True, exist_ok=True)
    for name in reversed(ADB_FILES):
        path = directory / name
        if path.is_file() and _digest(path) == hashes[name]:
            continue
        with tempfile.TemporaryDirectory(dir=directory) as folder:
            temp = Path(folder) / name
            shutil.copyfile(bundle / name, temp)
            if _digest(temp) != hashes[name]:
                raise OSError(f"ADB 文件校验失败：{name}")
            try:
                temp.replace(path)
            except OSError:
                # 并发首次启动时，另一个实例可能已经发布并开始使用该文件。
                if not path.is_file() or _digest(path) != hashes[name]:
                    raise
    return directory / "adb.exe"

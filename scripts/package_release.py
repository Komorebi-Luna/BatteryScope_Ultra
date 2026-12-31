# SPDX-License-Identifier: GPL-3.0-only
"""Validate and package a native Windows release. Run scripts/build_official.py first."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
APP = "BatteryScope_Ultra"
EXE = APP + ".exe"
RELEASE_TAG = "V4.3.5"
PREFIX = "BatteryScope Ultra/"
SRC = ROOT / "dist" / APP
OUT = ROOT / "release" / f"{APP}_{RELEASE_TAG}_Windows_x64.zip"
DOCS = {"LICENSE", "README.md", "使用说明.txt", "更新日志.txt", "SOURCE_CODE.md",
        "THIRD_PARTY_NOTICES.md", "SECURITY.md", "CONTRIBUTING.md", "PRIVACY.md"}
NATIVE = {"app", "charge", "wireless", "windows_runtime", "ui/charts", "ui/optics",
          "ui/report", "ui/theme", "ui/wireless"}
QT = {"Core", "Gui", "Network", "Widgets", "PrintSupport", "OpenGL", "Svg"}
PLUGINS = {"qtuiotouchplugin", "qsvgicon", "qgif", "qicns", "qico", "qjpeg", "qsvg",
           "qtga", "qtiff", "qwbmp", "qwebp", "qnetworklistmanager", "qdirect2d",
           "qminimal", "qoffscreen", "qwindows", "qmodernwindowsstyle", "qcertonlybackend",
           "qopensslbackend", "qschannelbackend"}
ADB = {"adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt", "source.properties"}
DENY_DIRS = {"data", "runtime", "backup", "_private_backup", "snapshots", "build", "dist",
             "tmp", "temp", "cache", "__pycache__", ".git", ".venv", "release", "output"}
DENY_FILES = {"history.csv", "history_devices.json", "config.json", "adbkey", "adbkey.pub",
              "local.properties", ".env"}
DENY_EXT = {".apk", ".apks", ".xapk", ".dex", ".smali", ".jks", ".pfx", ".p12", ".key",
            ".pem", ".log", ".tmp", ".pdb", ".csv", ".bak", ".dmp", ".pyc", ".7z", ".miora"}
NOTICES = {"LICENSES/Qt-Third-Party-Notices.txt", "LICENSES/Python-Vendored.txt",
           "LICENSES/Runtime-Licenses.txt", "LICENSES/Additional-Runtime-Notices.md",
           "LICENSES/GPL-3.0.txt", "LICENSES/LGPL-3.0.txt", "LICENSES/Qt-LGPLv3-NOTICE.txt",
           "LICENSES/Apache-2.0.txt", "LICENSES/Android-Platform-Tools-NOTICE.txt",
           "LICENSES/OFL-1.1.txt", "LICENSES/Segno-BSD-3-Clause.txt", "LICENSES/Python-PSF.txt",
           "LICENSES/PyInstaller-GPLv2-with-exception.txt", "LICENSES/Setuptools-MIT.txt",
           "LICENSES/Packaging-Apache-2.0.txt", "LICENSES/Packaging-BSD-2-Clause.txt"}
ASSETS = {"assets/app.png", "assets/BatteryScopeUI.ttf", "assets/OFL.txt", "assets/Segno-LICENSE.txt"}


def check_path(name: str) -> None:
    parts = name.casefold().split("/")
    if ("\\" in name or ":" in name or any(s in {"", ".", ".."} or s.endswith((" ", "."))
            or s in DENY_DIRS or s.startswith(("data_", ".env.")) for s in parts)
            or parts[-1] in DENY_FILES or PurePosixPath(parts[-1]).suffix in DENY_EXT):
        raise ValueError(f"Unsafe path: {name}")
    base = parts[-1]
    if base.endswith(".dll") and base.startswith(("api-ms-win-", "ext-ms-win-", "ucrtbase",
            "msvcp140", "vcruntime140", "concrt140", "qt6virtualkeyboard", "qtvirtualkeyboard",
            "qt6qml", "qt6quick", "qt6pdf", "qpdf", "pdfium", "opengl32sw", "qt6webengine")):
        raise ValueError(f"Unexpected runtime: {name}")


def validate(names: list[str]) -> None:
    if len({n.casefold() for n in names}) != len(names):
        raise ValueError("Duplicate or case-conflicting paths")
    for name in names:
        check_path(name)
        if name not in DOCS | NOTICES | {EXE} and not name.startswith(("docs/", "_internal/")):
            raise ValueError(f"Unexpected top-level entry: {name}")
    needed = DOCS | NOTICES | {EXE, "docs/PROVENANCE.md", "docs/THIRD_PARTY_INVENTORY.md",
        "docs/CHANGELOG-V4.0.md", "docs/CHANGELOG-V4.1.md", "docs/CHANGELOG-V4.2.md", "docs/CHANGELOG-V4.3.md",
        "docs/CHANGELOG-V4.3.1.md", "docs/CHANGELOG-V4.3.2.md", "docs/CHANGELOG-V4.3.3.md", "docs/CHANGELOG-V4.3.4.md", "docs/CHANGELOG-V4.3.5.md",
        "docs/screenshots/monitor.png", "docs/screenshots/capacity-ai-search.png",
        "docs/screenshots/history-confidence.png", "docs/screenshots/charge-session.png",
        "_internal/BatteryScopeUpdater.exe",
        "_internal/python313.dll",
        "_internal/PySide6/plugins/platforms/qwindows.dll", "_internal/base_library.zip",
        "_internal/PySide6/pyside6.abi3.dll", "_internal/shiboken6/shiboken6.abi3.dll"}
    needed.update(f"_internal/{n}.pyd" for n in NATIVE)
    needed.update(f"_internal/{n}" for n in ASSETS)
    needed.update("_internal/" + lib for lib in ("libssl-3.dll", "libcrypto-3.dll", "libffi-8.dll"))
    missing = needed - set(names)
    if missing:
        raise ValueError(f"Missing release files: {sorted(missing)}")
    if {n for n in names if n.startswith("_internal/platform-tools/")} != {
            "_internal/platform-tools/" + n for n in ADB}:
        raise ValueError("Unexpected ADB file set")
    plugins = [PurePosixPath(n).stem for n in names if n.startswith("_internal/PySide6/plugins/")
               and n.lower().endswith(".dll")]
    if sorted(plugins) != sorted(PLUGINS):
        raise ValueError("Qt plugin list changed. Review licenses before publishing.")
    if {n for n in names if n.startswith("_internal/PySide6/Qt6") and n.endswith(".dll")} != {
            f"_internal/PySide6/Qt6{n}.dll" for n in QT}:
        raise ValueError("Qt module list changed. Review licenses before publishing.")


def main() -> int:
    files = {}
    for path in SRC.rglob("*"):
        rel = path.relative_to(SRC)
        if rel.parts[0].casefold() in {"data", "runtime"}:
            continue
        if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(SRC.resolve()):
            raise ValueError(f"Link or external file: {rel}")
        if path.is_file():
            files[rel.as_posix()] = path
    validate(list(files))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUT.parent) as folder:
        tmp = Path(folder) / OUT.name
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for name in sorted(files):
                z.write(files[name], PREFIX + name)
        with zipfile.ZipFile(tmp) as z:
            if z.testzip() or any(not n.startswith(PREFIX) for n in z.namelist()):
                raise ValueError("ZIP integrity or prefix check failed")
            validate([n[len(PREFIX):] for n in z.namelist()])
            for name, path in files.items():
                data = z.read(PREFIX + name)
                if data != path.read_bytes():
                    raise ValueError(f"Archive content differs: {name}")
                ref = name.removeprefix("_internal/")
                if name in DOCS | NOTICES or name.startswith("docs/") or ref in ASSETS or ref.startswith("platform-tools/"):
                    if data != (ROOT / ref).read_bytes():
                        raise ValueError(f"Outdated release material: {name}")
                if ref in {m + ".pyd" for m in NATIVE} and data != (ROOT / "build/native" / ref).read_bytes():
                    raise ValueError(f"Outdated native module: {name}")
            with zipfile.ZipFile(io.BytesIO(z.read(PREFIX + "_internal/base_library.zip"))) as nested:
                if nested.testzip():
                    raise ValueError("base_library.zip CRC failed")
        os.replace(tmp, OUT)
    print(f"OK {OUT.name} files={len(files)} size={OUT.stat().st_size} sha256={hashlib.sha256(OUT.read_bytes()).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

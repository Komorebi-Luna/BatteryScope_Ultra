# SPDX-License-Identifier: GPL-3.0-only
"""One-click PyInstaller build script for BatteryScope Ultra.

Usage:
    python scripts/build.py              # run tests, build onefile dist/BatteryScope_Ultra.exe
    python scripts/build.py --onedir     # run tests, build official onedir dist/BatteryScope_Ultra/
    python scripts/build.py --skip-test  # skip test runner and build directly
    python scripts/build.py --clean-only # remove build/ and dist/
"""
from __future__ import annotations

import argparse
import ctypes
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_FILE = ROOT / "BatteryScope_Ultra.spec"
EXE_NAME = "BatteryScope_Ultra.exe"
APP_NAME = "BatteryScope_Ultra"
DOC_FILES = ("使用说明.txt", "更新日志.txt", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md", "SOURCE_CODE.md", "PRIVACY.md", "SECURITY.md", "CONTRIBUTING.md")
DOC_DIRS = ("LICENSES", "docs")


def _verify_deps() -> None:
    missing = [mod for mod in ("PySide6", "PyInstaller", "segno") if importlib.util.find_spec(mod) is None]
    if missing:
        raise SystemExit(
            f"缺少构建依赖：{', '.join(missing)}\n"
            f"请先执行：pip install -r requirements-dev.txt"
        )


def _run_tests() -> None:
    print("[build] Running test suite...")
    import os
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1")
    subprocess.check_call([sys.executable, str(ROOT / "tests" / "run_all.py"), "--require-all"], cwd=str(ROOT), env=env)


def _verify_pe_icon(exe_path: Path) -> None:
    if sys.platform != "win32":
        return
    shell32 = ctypes.windll.shell32
    user32 = ctypes.windll.user32
    cnt = shell32.ExtractIconExW(str(exe_path), -1, None, None, 0)
    hl = (ctypes.c_void_p * 1)()
    hs = (ctypes.c_void_p * 1)()
    got = shell32.ExtractIconExW(str(exe_path), 0, hl, hs, 1)
    ok = cnt >= 1 and got >= 1 and bool(hl[0]) and bool(hs[0])
    if hl[0]:
        user32.DestroyIcon(hl[0])
    if hs[0]:
        user32.DestroyIcon(hs[0])
    if not ok:
        raise RuntimeError(f"PE icon verification failed for {exe_path}")
    print(f"[build] Win32 PE icon verified (groups={cnt}, handles={got})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build standalone BatteryScope Ultra executable")
    ap.add_argument("--skip-test", action="store_true", help="Skip pre-build unit tests")
    ap.add_argument("--onedir", action="store_true", help="Build official onedir folder (recommended for LGPL-3.0 Qt compliance)")
    ap.add_argument("--clean", action="store_true", help="Pass --clean to PyInstaller")
    ap.add_argument("--clean-only", action="store_true", help="Remove build/ and dist/ and exit")
    args = ap.parse_args(argv)

    if args.clean_only:
        for folder in (ROOT / "build", ROOT / "dist"):
            if folder.exists():
                shutil.rmtree(folder)
                print(f"[clean] removed {folder}")
        return 0

    _verify_deps()
    if not args.skip_test:
        _run_tests()

    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm"]
    if args.clean:
        cmd.append("--clean")
    cmd.append(str(SPEC_FILE))
    build_env = dict(os.environ)
    if args.onedir:
        build_env["BATTERYSCOPE_ONEDIR"] = "1"
    print("[build] Executing:", " ".join(cmd), "(onedir)" if args.onedir else "(onefile)")
    subprocess.check_call(cmd, cwd=str(ROOT), env=build_env)

    dist_dir = ROOT / "dist"
    if args.onedir:
        app_dir = dist_dir / APP_NAME
        exe_path = app_dir / EXE_NAME
        if not exe_path.is_file():
            raise FileNotFoundError(f"Expected output not found: {exe_path}")
        helper = ROOT / "build" / "updater" / "BatteryScopeUpdater.exe"
        if not helper.is_file():
            raise FileNotFoundError(
                "Expected updater helper missing: compile scripts/updater_helper.c or run scripts/build_official.py"
            )
        shutil.copy2(helper, app_dir / "_internal" / helper.name)
        copy_target = app_dir
    else:
        exe_path = dist_dir / EXE_NAME
        if not exe_path.is_file():
            raise FileNotFoundError(f"Expected output not found: {exe_path}")
        copy_target = dist_dir

    # Never bundle local phone history or overwrite per-model user settings.
    for doc_name in DOC_FILES:
        doc_src = ROOT / doc_name
        if doc_src.is_file():
            shutil.copy2(doc_src, copy_target / doc_name)
    for dir_name in DOC_DIRS:
        src_dir = ROOT / dir_name
        if src_dir.is_dir():
            dst_dir = copy_target / dir_name
            shutil.copytree(src_dir, dst_dir, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("*.miora"))

    _verify_pe_icon(exe_path)
    subprocess.run([str(exe_path), "--self-test"], cwd=copy_target, check=True, timeout=70)
    if args.onedir:
        total = sum(f.stat().st_size for f in app_dir.rglob("*") if f.is_file())
        print(f"[ok] Built {app_dir} (exe {exe_path.stat().st_size:,} bytes, folder {total:,} bytes)")
    else:
        print(f"[ok] Built {exe_path} ({exe_path.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

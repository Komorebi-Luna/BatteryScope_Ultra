# SPDX-License-Identifier: GPL-3.0-only
"""One-click official Windows build: native modules -> onedir -> release ZIP.

Usage (Windows x64):
    python scripts/build_official.py [--skip-test]

Requirements: packages in requirements-build-lock.txt, Python 3.13 x64 headers/lib,
and Zig 0.13.0 available via ZIG_EXE or PATH.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NATIVE_OUT = ROOT / "build" / "native"


def run(cmd: list[str], *, env: dict | None = None, cwd: Path = ROOT) -> None:
    print("[official]", " ".join(cmd), flush=True)
    subprocess.check_call(cmd, cwd=str(cwd), env=env)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    skip_test = "--skip-test" in args
    # Ensure native outputs are rebuilt from current sources: remove stale .pyd/.c only
    # (PyInstaller cache directory build/BatteryScope_Ultra is managed by PyInstaller).
    if NATIVE_OUT.exists():
        for p in list(NATIVE_OUT.rglob("*.pyd")) + list(NATIVE_OUT.rglob("*.c")):
            try:
                p.unlink()
            except OSError:
                pass
    run([sys.executable, str(ROOT / "scripts" / "compile_native.py")])
    pyds = {p.stem for p in NATIVE_OUT.rglob("*.pyd") if p.is_file()}
    expected = {"app", "charge", "wireless", "windows_runtime", "charts", "optics", "report", "theme"}
    missing = expected - pyds
    if missing:
        raise SystemExit(f"native modules missing after compile: {sorted(missing)}")
    env = dict(os.environ)
    env["BATTERYSCOPE_NATIVE"] = "1"
    env["PYTHONUTF8"] = "1"
    build_cmd = [sys.executable, str(ROOT / "scripts" / "build.py"), "--onedir"]
    if skip_test:
        build_cmd.append("--skip-test")
    run(build_cmd, env=env)
    run([sys.executable, str(ROOT / "scripts" / "package_release.py")])
    print("[official] done", time.strftime("%Y-%m-%d %H:%M:%S"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

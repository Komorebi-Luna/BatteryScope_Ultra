# SPDX-License-Identifier: GPL-3.0-only
"""Compile project modules with Cython and Zig for the Windows x64 release."""
from pathlib import Path
import os, sys, subprocess
from concurrent.futures import ThreadPoolExecutor
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "build" / "native"
OUT.mkdir(parents=True, exist_ok=True)
zig = os.environ.get("ZIG_EXE", "zig")
os.environ["ZIG_GLOBAL_CACHE_DIR"] = str(ROOT / "build" / "zig-global")
os.environ["ZIG_LOCAL_CACHE_DIR"] = str(ROOT / "build" / "zig-local")
base = Path(sys.base_prefix)
modules = ["app","charge","wireless","windows_runtime","ui.theme","ui.charts","ui.report","ui.optics","ui.wireless"]


def compile_one(module):
    filename = module.replace(".", "/")
    src = ROOT / (filename + ".py")
    dest = OUT / (filename + ".pyd")
    dest.parent.mkdir(exist_ok=True, parents=True)
    if dest.exists() and dest.stat().st_mtime > max(src.stat().st_mtime, Path(__file__).stat().st_mtime):
        return
    c = dest.with_suffix(".c")
    subprocess.run([sys.executable, "-m", "cython", "-3", "--no-docstrings",
        "-X", "annotation_typing=False", "-X", "embedsignature=False",
        "--module-name",module, "-o", str(c), filename + ".py"], cwd=ROOT, check=True)
    subprocess.run([zig, "cc", "-shared", "-O1", "-g0", "-s", "-DNDEBUG",
        "-DCYTHON_CLINE_IN_TRACEBACK=0", "-I"+str(base/"include"), str(c),
        str(base/"libs/python313.lib"), "-o", str(dest)], cwd=ROOT, check=True)
    print("compiled",module,dest.stat().st_size,flush=True)


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(compile_one, sys.argv[1:] or modules))


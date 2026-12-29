# SPDX-License-Identifier: GPL-3.0-only
"""
charge.py —— Android 电池状态采集与长期健康跟踪（BatteryScope Ultra 强化版）

数据来源（公开但非契约的系统接口，厂商实现差异较大，独立实现）
    · adb shell dumpsys battery            AOSP BatteryService 状态转储
    · adb shell dumpsys batteryproperties  底层电池属性转储（部分机型提供）
    · /sys/class/power_supply/*/           Linux 内核 power_supply 类节点
    · /sys/class/oplus_chg/battery/        欧加系（一加/OPPO/realme）私有节点
    · adb shell getprop                    Android 系统属性

V2.0 使用只读接口，支持系统属性、Health HAL、内核 uevent 与厂商扩展字段。
不以设备上报的设计容量作为可信基准。保留原 20 列历史格式、额定和典型双口径。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
from collections import deque
from datetime import datetime
from pathlib import Path
from statistics import median

import windows_runtime

APP_DIR = Path(__file__).resolve().parent
DATA_WARNING = ""
if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
    DATA_DIR, DATA_WARNING = windows_runtime.data_directory(APP_DIR / "data")
else:
    DATA_DIR = APP_DIR / "data"
HISTORY_CSV = DATA_DIR / "history.csv"
CONFIG_JSON = DATA_DIR / "config.json"
SNAP_DIR = DATA_DIR / "snapshots"

IS_WIN = os.name == "nt"
NO_WINDOW = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
ADB_NAMES = ("adb.exe", "adb") if IS_WIN else ("adb",)

RETEST_GUIDANCE = "充到 100% 后继续加充 20–40 分钟（至少 20 分钟）；刚充到 100% 时电量计尚未完成满充学习，FCC 和 SOH 误差会比较大。完成全部步骤后，连接电脑并息屏静置 2 分钟不亮屏，再采集。"

STATUS_TEXT = {
    1: "未知",
    2: "充电中",
    3: "放电中",
    4: "未充电",
    5: "系统报满",
}

HEALTH_TEXT = {
    1: "未知",
    2: "良好",
    3: "过热",
    4: "损坏",
    5: "过压",
    6: "故障",
    7: "过冷",
}

_NODE_UNITS = {
    "current_now_ua": "uA", "current_now_ma": "mA",
    "current_avg_ua": "uA", "current_avg_ma": "mA",
    # 三星等 ROM 在同一目录另放带明确 µA 后缀的别名节点
    "batt_current_ua_now": "uA", "batt_current_ua_avg": "uA",
    "voltage_now_uv": "uV", "voltage_now_mv": "mV",
    "vbat_mv": "mV",
}

SYSFS_FIELDS = (
    "charge_full",
    "charge_full_design",
    "cycle_count",
    "battery_cycle",
    "capacity",
    "voltage_now",
    "current_now",
    "temp",
    "status",
    "health",
    "charge_counter",
    "present",
    "voltage_max_design",
    "voltage_min_design",
    "batt_soh",
    "batt_fcc",
    "battery_fcc",
    "battery_soh",
    "battery_rm",
    "design_capacity",
    *_NODE_UNITS,
    "soh",
    "batt_asoc",
    "current_avg",
    "type",
)

OPLUS_BATTERY_DIR = "/sys/class/oplus_chg/battery"
OPLUS_FIELDS = (
    "battery_fcc",
    "battery_rm",
    "battery_soh",
    "design_capacity",
    "battery_manu_date",
)

# 核心健康度算法沿用历史规则（vivo 双电芯仅上报单芯时按 ×2 折算等）。
# 注意：这里只影响 FCC/SOH 口径，与用户手动选择的“单电芯/串联双电芯”功率开关无关。
DUAL_CELL_MODELS = {"V2157A", "V2301A"}

# 本版本不内置机型容量数据库：容量基准只来自用户手动填写（按机型保存在配置中）。
# 实时监控的电压/功率折算由用户选择的电芯类型（cells=1 单电芯，cells=2 串联双电芯）决定。

CSV_FIELDS = [
    "collected_at",
    "brand",
    "model",
    "android",
    "sdk",
    "level_pct",
    "status_text",
    "temp_c",
    "voltage_v",
    "current_a",
    "power_w",
    "charge_full_mah",
    "design_mah",
    "capacity_source",
    "health_pct",
    "cycles",
    "cycles_source",
    "rated_mah",
    "typical_mah",
    "health_typical",
]
_CSV_FIELD_COUNT = len(CSV_FIELDS)
_CSV_FIELDS_SET = frozenset(CSV_FIELDS)

ADB_HINT = (
    "\n"
    "  本机未找到 adb，脚本无法与手机通信。安装方式：\n"
    "\n"
    "    方式一（推荐）下载官方 Platform Tools\n"
    "      https://developer.android.com/tools/releases/platform-tools\n"
    "      解压后把 platform-tools 文件夹整个放到本脚本所在目录，\n"
    "      脚本会自动识别 ./platform-tools/adb.exe\n"
    "\n"
    "    方式二 把解压出来的 adb.exe 直接放到本脚本目录\n"
    "\n"
    "    方式三 已装 Android Studio，则 adb 通常位于\n"
    "      %LOCALAPPDATA%\\Android\\Sdk\\platform-tools\\adb.exe\n"
    "\n"
    "  另外也可以用环境变量指定：\n"
    "      set ADB_PATH=D:\\tools\\platform-tools\\adb.exe\n"
)

# ── 全局预编译正则（消除热路径重复查找/编译开销） ──
SOH_KEY_RE = re.compile(
    r"(?i)(battery[._\- ]?soh|batt[._\- ]?soh|state[._\- ]?of[._\- ]?health|"
    r"battery[._\- ]?health|max[._\- ]?battery[._\- ]?capacity|battery[._\- ]?max[._\- ]?capacity)",
    re.IGNORECASE,
)
_GETPROP_RE = re.compile(r"^\[([^\]]+)\]:\s*\[(.*)\]\s*$")
_SAFE_SYSFS_DIR_RE = re.compile(r"^[A-Za-z0-9._:+\-]+$")
_CYCLE_STRICT_RE = re.compile(r"android\.os\.extra\.CYCLE_COUNT=(\d+)")
_CYCLE_LOOSE_RE = re.compile(r"(?:^|[^A-Za-z0-9_])CYCLE_COUNT=(\d+)")
_VENDOR_SOH_RE = re.compile(
    r"(?i)(?:soh|state_of_health|battery_health)\s*[:=]\s*([0-9]{1,4}(?:\.[0-9]+)?)"
)
_STATS_EST_RE = re.compile(r"estimated battery capacity:\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_STATS_LRN_RE = re.compile(r"^\s*(?:last\s+)?learned battery capacity:\s*(\d+(?:\.\d+)?)", re.IGNORECASE | re.MULTILINE)
_SLUG_RE = re.compile(r"[^0-9A-Za-z._\-\u4e00-\u9fff]")
_CURRENT_NUM_RE = re.compile(r"([+\-]?\d+(?:\.\d+)?)")

_KNOWN_ADB_STATES = frozenset({
    "device",
    "offline",
    "unauthorized",
    "authorizing",
    "recovery",
    "sideload",
    "bootloader",
    "rescue",
    "host",
    "connecting",
})

_WIN_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    "COM0", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT0", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
})

_TRUSTED_BASIS = frozenset({"本机设置"})
_HEALTH_SOURCE_MAP = {
    "sysfs": "实测",
    "oplus": "厂商节点",
    "framework": "电池服务",
    "learned": "学习值",
    "estimated": "反推",
    "stats": "估算",
}

# ── 线程安全锁与静态设备元数据 TTL 缓存 ──
_CONFIG_LOCK = threading.RLock()
_HISTORY_LOCK = threading.RLock()
_SNAP_LOCK = threading.RLock()
_CACHE_LOCK = threading.RLock()

# key = (adb.exe, adb.serial or "") -> {"ts": monotonic, "device": dict, "props": dict, "active_dirs": list[str] | None, "has_oplus": bool | None}
_DEVICE_CACHE: dict[tuple[str, str], dict] = {}
_DEVICE_CACHE_TTL_SEC = 300.0
_SYSFS_HINT_TTL_SEC = 120.0

# 批处理 shell 唯一分段标记（避免与任何 Android 输出冲突）
_SEC_PREFIX = "__BS_SEC_9F4A2C__"
_DIR_PREFIX = "__BS_DIR_9F4A2C__"
_OPLUS_PREFIX = "__BS_OPLUS_9F4A2C__"
_BATCH_END = "__BS_END_9F4A2C__"
_GREP_OK_MARK = "__BS_GREP_OK_9F4A2C__"
_NO_GREP_MARK = "__BS_NO_GREP_9F4A2C__"
_SET_PREFIX = "__BS_SET_9F4A2C__"
_SVC_PREFIX = "__BS_SVC_9F4A2C__"
_DIR_LOCKED = "__BS_DIR_LOCKED__=1"

_SYSFS_FIELDS_SH = " ".join(SYSFS_FIELDS)
_OPLUS_FIELDS_SH = " ".join(OPLUS_FIELDS)
_LIGHT_SYSFS_FIELDS_SH = " ".join((
    "charge_full", "charge_full_design", "capacity", "voltage_now",
    "current_now", "temp", "status", "health", "charge_counter",
    "battery_fcc", "batt_fcc", "battery_rm", "current_avg", "type",
    *_NODE_UNITS,
))


def _sh_quote(s: str) -> str:
    """零依赖 POSIX shell 单引号安全转义（等同 shlex.quote）。"""
    if not s:
        return "''"
    if _SAFE_SYSFS_DIR_RE.fullmatch(s):
        return s
    return "'" + s.replace("'", "'\"'\"'") + "'"


def _is_safe_sysfs_dir(name: str) -> bool:
    """只接受合法的 power_supply 子目录名，拒绝路径穿越与 ls 报错行。"""
    if not name or name in (".", ".."):
        return False
    if len(name) > 128 or name.endswith(":"):
        return False
    return bool(_SAFE_SYSFS_DIR_RE.fullmatch(name))


def clear_device_cache(serial: str | None = None) -> None:
    """清空静态设备缓存（供换机/单元测试/诊断调用）。"""
    with _CACHE_LOCK:
        if serial is None:
            _DEVICE_CACHE.clear()
        else:
            keys = [k for k in _DEVICE_CACHE if k[1] == (serial or "")]
            for k in keys:
                _DEVICE_CACHE.pop(k, None)


def _unique_tmp_path(target: Path) -> Path:
    token = f"{os.getpid()}.{threading.get_ident()}.{time.monotonic_ns()}.{os.urandom(3).hex()}"
    return target.with_name(f"{target.name}.{token}.tmp")


def _replace_with_retry(src: Path, dst: Path, retries: int = 3) -> None:
    """在 Windows 下对防病毒/索引器造成的瞬态 PermissionError 做短暂退避重试。"""
    delay = 0.02
    for attempt in range(retries + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if not IS_WIN or attempt >= retries:
                raise
            time.sleep(delay)
            delay *= 2.0


def _write_text_atomic(target: Path, content: str, encoding: str = "utf-8") -> None:
    """写唯一临时文件 -> flush -> fsync -> 原子替换，确保异常中断不损坏原文件。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = _unique_tmp_path(target)
    try:
        with open(tmp, "w", encoding=encoding, newline="") as handle:
            handle.write(content)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        _replace_with_retry(tmp, target)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _sanitize_json_obj(obj):
    """递归清洗非有限浮点（NaN / ±Inf -> None），确保输出严格符合 RFC 8259 JSON。"""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_obj(v) for v in obj]
    if isinstance(obj, tuple):
        return [_sanitize_json_obj(v) for v in obj]
    return obj


# ────────────────────────────── 终端配色与排版工具（保留 CLI 兼容） ──────────────────────────────


class Palette:
    """按需启用的 ANSI 着色。任何环境不支持时自动降级为纯文本。"""

    def __init__(self, enabled: bool):
        self.enabled = bool(enabled)

    def _wrap(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.enabled else str(text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36", text)

    def green(self, text: str) -> str:
        return self._wrap("32", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33", text)

    def red(self, text: str) -> str:
        return self._wrap("31", text)

    def blue(self, text: str) -> str:
        return self._wrap("34", text)


def _enable_ansi_on_windows() -> bool:
    """现代 Windows 控制台需要一次初始化才认 ANSI 转义。"""
    if not IS_WIN:
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        if mode.value & 0x0004:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


def dwidth(text: str) -> int:
    """终端显示宽度：东亚宽字符占 2 列。"""
    total = 0
    for ch in str(text):
        total += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return total


def pad(text: str, width: int, align: str = "left") -> str:
    s = str(text)
    gap = max(0, width - dwidth(s))
    if align == "right":
        return " " * gap + s
    if align == "center":
        left = gap // 2
        return " " * left + s + " " * (gap - left)
    return s + " " * gap


def ascii_only() -> bool:
    enc = (getattr(sys.stdout, "encoding", None) or "").lower()
    return enc in ("ascii", "ansi_x3.4-1968", "cp437")


# ────────────────────────────── ADB 探测与命令执行 ──────────────────────────────


def _resolve_adb_candidate(raw_path: str | Path) -> str | None:
    """若是可执行文件直接返回；若是目录则检查其下 adb.exe/adb 与 platform-tools/adb.exe。"""
    try:
        p = Path(os.path.expandvars(str(raw_path))).expanduser()
        if p.is_file() and (not IS_WIN or p.suffix.lower() == ".exe"):
            return str(p.resolve())
        if p.is_dir():
            for sub in (p, p / "platform-tools"):
                for name in ADB_NAMES:
                    cand = sub / name
                    if cand.is_file():
                        return str(cand.resolve())
    except (OSError, ValueError, RuntimeError):
        return None
    return None


def find_adb() -> str | None:
    """优先级：ADB_PATH → EXE 内置 → 本目录 → SDK → PATH。"""
    explicit = (os.environ.get("ADB_PATH") or "").strip().strip('"').strip("'")
    if explicit:
        hit = _resolve_adb_candidate(explicit)
        if hit:
            return hit

    bundle = getattr(sys, "_MEIPASS", None)
    if IS_WIN and getattr(sys, "frozen", False) and bundle:
        source = Path(bundle) / "platform-tools"
        for cache in (windows_runtime.user_root() / "platform-tools", APP_DIR / "runtime" / "platform-tools"):
            try:
                return str(windows_runtime.stage_adb(source, cache))
            except OSError:
                # 用户目录受限时允许便携缓存，二者均不可用再查找已有 SDK。
                continue

    candidates: list[Path] = []
    for name in ADB_NAMES:
        candidates.append(APP_DIR / "platform-tools" / name)
        candidates.append(APP_DIR / name)

    for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT", "ANDROID_SDK"):
        root = (os.environ.get(key) or "").strip().strip('"').strip("'")
        if not root:
            continue
        rp = Path(os.path.expandvars(root))
        for name in ADB_NAMES:
            candidates.append(rp / "platform-tools" / name)

    local_env = (os.environ.get("LOCALAPPDATA") or "").strip()
    local = Path(local_env) if local_env else (Path.home() / "AppData" / "Local")
    for name in ADB_NAMES:
        candidates.append(local / "Android" / "Sdk" / "platform-tools" / name)

    for path in candidates:
        try:
            if path.is_file():
                return str(path)
        except OSError:
            continue

    which_hit = shutil.which("adb.exe" if IS_WIN else "adb")
    if which_hit and Path(which_hit).is_file():
        return which_hit
    return None


def _decode_adb(data: bytes) -> str:
    """Android outputs UTF-8. The native Windows client can print paths in the local code page."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("mbcs" if IS_WIN else "utf-8", errors="replace")


class Adb:
    def __init__(self, executable: str, serial: str | None = None, cancel_event: threading.Event | None = None,
                 *, server_port: int | None = None):
        self.exe = executable
        self.serial = serial
        self.cancel_event = cancel_event
        self.server_port = server_port

    def _base(self) -> list[str]:
        base = [self.exe]
        if self.server_port:
            base.extend(["-P", str(self.server_port)])
        if self.serial:
            base.extend(["-s", self.serial])
        return base

    def _execute(self, command: list[str], timeout: float, *, stdin_data=None) -> tuple[int, bytes, bytes]:
        if self.cancel_event is None:
            proc = subprocess.run(command, stdin=subprocess.DEVNULL if stdin_data is None else None,
                                  input=stdin_data, capture_output=True,
                                  timeout=timeout, creationflags=NO_WINDOW)
            return proc.returncode, proc.stdout, proc.stderr
        cancelled = (1, b"", "已取消读取".encode())
        if self.cancel_event.is_set():
            return cancelled
        with subprocess.Popen(command, stdin=subprocess.DEVNULL if stdin_data is None else subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, creationflags=NO_WINDOW) as proc:
            if stdin_data is not None:
                try:
                    proc.stdin.write(stdin_data)
                    proc.stdin.close()
                except BrokenPipeError:
                    pass
                proc.stdin = None
            deadline = time.monotonic() + timeout
            while True:
                left = deadline - time.monotonic()
                if self.cancel_event.is_set() or left <= 0:
                    # 只停止当前请求的客户端进程，不停止共享的 ADB 服务。
                    proc.kill()
                    proc.communicate()
                    if self.cancel_event.is_set():
                        return cancelled
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    out, err = proc.communicate(timeout=min(left, 0.15))
                    return proc.returncode, out, err
                except subprocess.TimeoutExpired:
                    continue

    def run(self, args: list[str], timeout: int = 25) -> tuple[int, str, str]:
        safe_timeout = timeout if (isinstance(timeout, (int, float)) and math.isfinite(timeout) and timeout > 0) else 25
        try:
            code, stdout, stderr = self._execute(self._base() + args, safe_timeout)
        except subprocess.TimeoutExpired:
            return (1, "", f"ADB 请求超时（{safe_timeout:g} 秒），请检查连接后重试。")
        except FileNotFoundError:
            return (1, "", "找不到 adb 可执行文件")
        except PermissionError:
            return (1, "", "Windows 拒绝启动 ADB，请检查目录访问权限或应用限制。")
        except OSError as exc:
            if getattr(exc, "winerror", None) in (193, 216):
                return (1, "", "ADB 与当前 Windows 架构不兼容，请检查平台工具版本。")
            return (1, "", str(exc))
        if IS_WIN and (code & 0xFFFFFFFF) in (0xC0000135, 0xC000007B):
            return (1, "", "ADB 依赖缺失或架构不匹配，请检查平台工具的两个 USB DLL。")
        return code, _decode_adb(stdout or b""), _decode_adb(stderr or b"")

    def shell(self, command: str, timeout: int = 25) -> tuple[int, str, str]:
        return self.run(["shell", command], timeout=timeout)


def server_running(port: int = 5037, timeout: float = 0.12) -> bool:
    """本机 ADB 服务的 TCP 端口是否已在监听（只探测，不启动服务）。"""
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def stop_adb_server(adb_exe: str, server_port: int | None = None, timeout: float = 5.0) -> bool:
    """关闭本机 ADB 服务。仅在程序退出时用于释放本程序启动的服务。"""
    if not adb_exe:
        return False
    try:
        if not os.path.isfile(adb_exe):
            return False
        rc, _, _ = Adb(adb_exe, server_port=server_port).run(["kill-server"], timeout=timeout)
        return rc == 0
    except Exception:
        return False


def _parse_adb_devices_output(text: str) -> list[dict]:
    """健壮解析 `adb devices -l` 输出，跳过 daemon 冷启动横幅与杂讯行。"""
    devices: list[dict] = []
    lines = text.splitlines()
    start_idx = 0
    for i, raw_line in enumerate(lines):
        if raw_line.strip().lower().startswith("list of devices attached"):
            start_idx = i + 1
            break

    for line in lines[start_idx:]:
        s = line.strip()
        if not s or s.startswith("* "):
            continue
        if "\t" not in s and " " not in s:
            continue
        parts = s.split()
        if len(parts) < 2:
            continue
        serial = parts[0]
        # 兼容 `no permissions (udev ...)` 两词状态
        if parts[1] == "no" and len(parts) >= 3 and parts[2].startswith("permissions"):
            state = "no permissions"
            extra = parts[3:]
        else:
            state = parts[1]
            extra = parts[2:]
            if state not in _KNOWN_ADB_STATES:
                continue
        model = ""
        for token in extra:
            if token.startswith("model:"):
                model = token.split(":", 1)[1]
                break
        devices.append({"serial": serial, "state": state, "model": model})
    return devices


def scan_devices(adb_exe: str, cancel_event: threading.Event | None = None) -> tuple[list[dict], str]:
    """保留设备列表和诊断；无设备与命令执行失败分开处理。"""
    adb = Adb(adb_exe, cancel_event=cancel_event)
    rc, output, err = adb.run(["devices", "-l"], timeout=20)
    if rc and re.search(r"unknown option|invalid option|usage:.*adb devices|unrecognized option", err or output, re.I):
        rc, output, err = adb.run(["devices"], timeout=20)
    if rc:
        detail = (err or output).strip()
        if re.search(r"cannot connect to daemon|failed to start daemon|server didn't ack", detail, re.I):
            return [], "ADB 服务无法启动，请检查端口占用或其他手机管理工具。"
        return [], detail.splitlines()[-1][:200] if detail else f"ADB 执行失败（退出码 {rc}）"
    devices = _parse_adb_devices_output(output)
    states = {dev["state"] for dev in devices}
    if states and "device" not in states:
        if states.intersection({"unauthorized", "authorizing"}):
            return devices, "请解锁手机，确认允许这台电脑进行 USB 调试。"
        if states.intersection({"offline", "connecting"}):
            return devices, "设备离线，请重新连接数据线并刷新。"
        if "no permissions" in states:
            return devices, "无法访问 USB 设备，请检查驱动和设备访问权限。"
        return devices, "请先让手机进入正常 Android 系统，再刷新设备。"
    return devices, ""


def list_devices(adb_exe: str) -> list[dict]:
    return scan_devices(adb_exe)[0]


# ────────────────────────────── 原始输出解析与数值清洗 ──────────────────────────────


_BATTERY_KEYS = {
    # AOSP BatteryService, older healthd dumps and AIDL HealthInfo.
    "batterycurrent": "vendor battery current",
    "batterylevel": "level", "batterystatus": "status", "batteryhealth": "health",
    "batterypresent": "present", "batteryvoltage": "voltage", "temp": "temperature",
    "batterytemperaturetenthscelsius": "temperature", "batterytemperature": "temperature",
    "currentnow": "current now",
    "currentavg": "current average", "currentaverage": "current average",
    "chargecounter": "charge counter", "chargecounteruah": "charge counter",
    "batterychargecounteruah": "charge counter",
    "batterycycle": "cycle count", "cyclecount": "cycle count", "batterycyclecount": "cycle count",
    "batteryfullchargeuah": "full charge", "fullcharge": "full charge",
    "fullchargeuah": "full charge", "chargefull": "full charge",
    "batteryfullchargedesigncapacityuah": "full charge design",
    "chargefulldesign": "full charge design", "fullchargedesign": "full charge design",
    "batterystateofhealth": "soh", "stateofhealth": "soh",
    "msavedbatteryasoc": "soh", "batteryasoc": "soh", "battasoc": "soh",
    "batterysoh": "soh", "battsoh": "soh",
}
_COMPACT_PAIR = re.compile(
    r"(?:^|[\s,{])([A-Za-z][A-Za-z_]*?(?:\s*[\[(][a-zµμ]+[\])])?)\s*[:=]\s*"
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
    r"(?:\s*(?:[uµμm]?[av]|(?:micro|milli)?(?:amp(?:ere)?s?|volts?)|[°c]+|[um]?ah)"
    r"\b(?!\s*[:=]))?|true|false)", re.I
)
_ELECTRICAL_KEY = re.compile(
    r"(batterycurrentaverage|currentaverage|currentavg|batterycurrentnow|currentnow|"
    r"batterycurrent|current|batteryvoltage|voltage(?:now)?|vbat)"
    r"(ua|ma|a|uv|mv|v|(?:micro|milli)?amp(?:ere)?s?|(?:micro|milli)?volts?)$"
)
_ELECTRICAL_UNITS = {
    "a": "a", "ma": "ma", "ua": "ua", "v": "v", "mv": "mv", "uv": "uv",
    "amp": "a", "milliamp": "ma", "microamp": "ua",
    "volt": "v", "millivolt": "mv", "microvolt": "uv",
}


def _battery_key(name: str) -> str:
    key = name.strip().lower()
    return _BATTERY_KEYS.get(re.sub(r"[\s_.-]", "", key), key)


def _electrical_unit(unit):
    token = unit.lower().replace("µ", "u").replace("μ", "u").rstrip("s")
    return _ELECTRICAL_UNITS.get(token.replace("ampere", "amp"), "")


def _save_battery_field(result, name, value):
    compact = re.sub(r"[\s_.()\[\]-]", "", name.lower()).replace("µ", "u").replace("μ", "u")
    match = _ELECTRICAL_KEY.fullmatch(compact)
    if match:
        field, label = match.groups()
        unit = _electrical_unit(label)
        voltage = "volt" in field or field == "vbat"
        if unit.endswith("v" if voltage else "a"):
            key = "voltage" if voltage else "current average" if field.endswith(("average", "avg")) else "current now"
            reading = _ELECTRICAL_VALUE.fullmatch(value.strip())
            if reading and reading[2] is None:
                value = f"{value} {unit}"
            result[key] = value
            return
    result[_battery_key(name)] = value


def parse_dumpsys_battery(text: str) -> dict:
    """兼容单字段转储、旧版 healthd 多字段行及 HealthInfo 对象。"""
    result: dict[str, str] = {}
    for line in (text or "").splitlines():
        if re.search(r"updates stopped(?!\s*[:=]\s*(false|0))", line, re.I):
            result["updates stopped"] = "true"
            continue
        normalized = re.sub(r"\b(battery current|current now|current average|current avg|charge counter|cycle count|full charge)(?=\s*(?:[:=]|[\[(]))",
                            lambda m: m[0].replace(" ", "_"), line, flags=re.I)
        pairs = _COMPACT_PAIR.findall(normalized)
        if len(pairs) > 1 or ("{" in line and pairs):
            for key, value in pairs:
                _save_battery_field(result, key, value.strip())
            continue
        pair = re.split(r"[:=]", line, maxsplit=1)
        if len(pair) == 2 and pair[0].strip() and pair[1].strip():
            _save_battery_field(result, pair[0], pair[1].strip())
    return result


def parse_getprop(text: str) -> dict:
    props: dict[str, str] = {}
    if not text:
        return props
    match_fn = _GETPROP_RE.match
    for line in text.splitlines():
        m = match_fn(line)
        if m:
            props[m.group(1)] = m.group(2)
    return props


def to_number(value, cast=float):
    """安全转为有限数值；拒绝 None、bool、空串以及 NaN / ±Inf。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            if isinstance(value, float) and not math.isfinite(value):
                return None
            num = cast(value)
        else:
            s = str(value).strip()
            if not s:
                return None
            num = cast(s)
    except (TypeError, ValueError, OverflowError):
        return None
    if isinstance(num, float) and not math.isfinite(num):
        return None
    return num


def _positive_finite(value) -> float | None:
    num = to_number(value, float)
    if num is None or num <= 0.0:
        return None
    return num


def _parse_kv_sysfs_lines(lines: list[str]) -> tuple[dict[str, str], int, bool]:
    """解析批处理 sysfs `key=value` 行，返回 (values, blocked_count, saw_kv)。"""
    values: dict[str, str] = {}
    blocked = 0
    saw_kv = False
    event_values = {}
    for raw_line in lines:
        line = raw_line.strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key.startswith("POWER_SUPPLY_"):
            field = key[len("POWER_SUPPLY_"):].lower()
            if field in SYSFS_FIELDS and value:
                event_values[field] = value
                saw_kv = True
            continue
        if key not in SYSFS_FIELDS and key not in OPLUS_FIELDS:
            continue
        saw_kv = True
        if value == "__DENIED__":
            blocked += 1
        elif value == "__MISSING__":
            # 节点本身不存在，不计入 SELinux 拒绝
            continue
        elif value:
            values[key] = value
    # A readable uevent may expose aggregated fields even on a restrictive ROM.
    for field, value in event_values.items():
        values.setdefault(field, value)
    return values, blocked, saw_kv


def _classify_sysfs_status(values: dict, blocked: int, saw_kv: bool) -> str:
    if blocked and not (values.keys() - {"type","present"}):
        return "denied"
    if values and blocked:
        return "partial"
    if values:
        return "readable"
    if blocked:
        return "denied"
    return "empty" if saw_kv else "unreadable"


# ────────────────────────────── sysfs / 厂商节点 / 广播采集 ──────────────────────────────


def _uevent_script(path: str) -> str:
    # Emit only battery measurements, never serial numbers or vendor metadata.
    keys = "|".join("POWER_SUPPLY_" + key.upper() for key in SYSFS_FIELDS)
    return (
        f'if [ -r "{path}/uevent" ]; then '
        'while IFS="=" read -r k v; do '
        f'case "$k" in {keys}) echo "$k=$v";; esac; '
        f'done 2>/dev/null < "{path}/uevent"; fi'
    )


def sysfs_dirs(adb: Adb) -> list[str]:
    rc, out, _ = adb.shell("ls -1 /sys/class/power_supply/ 2>/dev/null")
    if rc != 0:
        return []
    dirs: list[str] = []
    for raw in out.splitlines():
        d = raw.strip().rstrip("/")
        if _is_safe_sysfs_dir(d):
            dirs.append(d)
    return dirs


def read_sysfs(adb: Adb, directory: str) -> tuple[dict, str]:
    """读取一个 power_supply 目录下的可用字段，并准确区分「不存在」与「被拒绝」。

    状态取值：
        readable   至少读到一个字段，且无真实存在的字段被拒绝
        partial    读到了字段，但另有真实存在的字段被拒绝
        denied     存在字段但全部被拒绝（整目录受限）
        empty      无有效字段且无拒绝（如 usb/ac 不含电池容量字段）
        unreadable 目录名非法，或批量命令与逐字段读取均失败
    """
    clean_dir = (directory or "").strip().rstrip("/")
    if not _is_safe_sysfs_dir(clean_dir):
        return {}, "unreadable"

    q_base = _sh_quote(f"/sys/class/power_supply/{clean_dir}")
    # 用 POSIX 内建 `read -r` 读取单行 sysfs 节点，避免派生 21 个 cat 子进程；
    # 三态判定：[ -r ] 读取 / [ -e ]|[ -L ] 记 __DENIED__ / 不存在记 __MISSING__
    script = (
        f"b={q_base}; "
        f"for f in {_SYSFS_FIELDS_SH}; do "
        "p=\"$b/$f\"; "
        "if [ -r \"$p\" ]; then "
        "v=''; read -r v < \"$p\" 2>/dev/null || v=$(cat \"$p\" 2>/dev/null) || v=__DENIED__; "
        "echo \"$f=$v\"; "
        "elif [ -e \"$p\" ] || [ -L \"$p\" ]; then "
        "echo \"$f=__DENIED__\"; "
        "else echo \"$f=__MISSING__\"; fi; "
        "done; "
        + _uevent_script("$b")
        + f"; if ! ls \"$b\" >/dev/null 2>&1; then echo {_DIR_LOCKED}; fi"
    )
    rc, out, _ = adb.shell(script, timeout=25)
    out_lines = (out or "").splitlines()
    values: dict[str, str] = {}
    blocked = 0
    batch_worked = False
    if rc == 0 and out:
        values, blocked, batch_worked = _parse_kv_sysfs_lines(out_lines)
    if values or blocked:
        return values, _classify_sysfs_status(values, blocked, batch_worked)
    if any(line.strip() == _DIR_LOCKED for line in out_lines):
        return {}, "denied"

    if not batch_worked:
        for field in SYSFS_FIELDS:
            qp = _sh_quote(f"/sys/class/power_supply/{clean_dir}/{field}")
            rc, out, _ = adb.shell(f"cat {qp} 2>/dev/null", timeout=10)
            if rc == 0:
                v = out.strip()
                if v:
                    values[field] = v
        return values, ("readable" if values else "unreadable")
    return values, "empty"


def read_oplus_battery(adb: Adb) -> tuple[dict, str]:
    """单次 shell 探测并读取欧加系私有电池目录 /sys/class/oplus_chg/battery。"""
    q_dir = _sh_quote(OPLUS_BATTERY_DIR)
    script = (
        f"b={q_dir}; "
        "if [ ! -d \"$b\" ]; then echo __ABSENT__; "
        "else "
        f"for f in {_OPLUS_FIELDS_SH}; do "
        "p=\"$b/$f\"; "
        "if [ -r \"$p\" ]; then "
        "v=''; read -r v < \"$p\" 2>/dev/null || v=$(cat \"$p\" 2>/dev/null) || v=__DENIED__; "
        "echo \"$f=$v\"; "
        "elif [ -e \"$p\" ] || [ -L \"$p\" ]; then "
        "echo \"$f=__DENIED__\"; "
        "else echo \"$f=__MISSING__\"; fi; "
        "done; fi"
    )
    rc, out, _ = adb.shell(script, timeout=15)
    if rc != 0 or not out.strip() or "__ABSENT__" in out:
        return {}, "absent"
    values, blocked, saw_kv = _parse_kv_sysfs_lines(out.splitlines())
    if values and blocked:
        return values, "partial"
    if values:
        return values, "readable"
    if blocked:
        return values, "denied"
    return values, ("empty" if saw_kv else "absent")


def read_cycle_count_broadcast(adb: Adb) -> int | None:
    """从 sticky 广播里取循环次数（Android 14+ android.os.extra.CYCLE_COUNT）。

    Ultra 优化：
      1. 优先用 `command -v grep` + 哨兵标记区分「grep 正常执行但 0 命中」与「grep 不可用」，
         彻底消除旧版在 Android ≤13 或无该字段机型上重复拉取数 MB `dumpsys activity broadcasts` 的浪费。
      2. 优先匹配完整键名 `android.os.extra.CYCLE_COUNT=<n>`，避免第三方应用广播的同名后缀干扰。
    """
    cmd = (
        "if command -v grep >/dev/null 2>&1; then "
        "dumpsys activity broadcasts 2>/dev/null | grep -oE '(android\\.os\\.extra\\.)?CYCLE_COUNT=[0-9]+'; "
        f"echo {_GREP_OK_MARK}; "
        f"else echo {_NO_GREP_MARK}; fi"
    )
    rc, out, _ = adb.shell(cmd, timeout=12)
    if rc == 0 and _GREP_OK_MARK in out:
        for rx in (_CYCLE_STRICT_RE, _CYCLE_LOOSE_RE):
            for m in rx.finditer(out):
                val = to_number(m.group(1), int)
                if val is not None and val >= 0:
                    return val
        return None  # grep 确认运行完毕且无命中，不再二次全量拉取！

    # No grep: filter locally on the phone rather than transferring all broadcasts.
    if rc == 0 and _NO_GREP_MARK in out:
        rc, out, _ = adb.shell(
            "dumpsys activity broadcasts 2>/dev/null | while IFS= read -r line; do "
            "case \"$line\" in *android.os.extra.CYCLE_COUNT=*) "
            "v=${line#*android.os.extra.CYCLE_COUNT=}; "
            "echo \"android.os.extra.CYCLE_COUNT=${v%%[!0-9]*}\"; break;; esac; done",
            timeout=12,
        )
        if rc == 0 and (match := _CYCLE_STRICT_RE.search(out)):
            return to_number(match[1], int)
    return None


def _soh_from_value(raw) -> float | None:
    """把厂商上报的 SOH 归一成百分比。拒绝电量枚举(0~6)、mAh 容量(数千)等干扰值。"""
    value, unit = _quantity(raw.strip("[] ") if isinstance(raw, str) else raw)
    if value is None or unit not in ("", "%"):
        return None
    if 20.0 <= value <= 100.0:
        return round(float(value), 1)
    if not unit and 200.0 <= value <= 1000.0:
        return round(value / 10.0, 1)
    return None


def _sysfs_soh_from_value(raw) -> float | None:
    """解析内核 batt_soh / battery_soh（兼容 10..105% 与 200..1050 千分比，修复 101..199 被误除 10）。"""
    value, unit = _quantity(raw)
    if value is None or unit not in ("", "%"):
        return None
    if 10.0 <= value <= 105.0:
        return round(float(value), 1)
    if not unit and 200.0 <= value <= 1050.0:
        return round(value / 10.0, 1)
    return None


def probe_system_soh(adb: "Adb", props: dict, properties: dict) -> dict:
    """在系统各处找厂商口径的 SOH（Ultra：批量合并 6 次 settings + 4 次 dumpsys，且用 finditer 防枚举截断）。"""
    for key, value in (properties or {}).items():
        if SOH_KEY_RE.fullmatch(str(key)):
            val = _soh_from_value(value)
            if val is not None:
                return {"value": val, "source": f"batteryproperties:{key}"}

    for key, value in (props or {}).items():
        if (found := SOH_KEY_RE.search(str(key))) and found.end() == len(key):
            val = _soh_from_value(value)
            if val is not None:
                return {"value": val, "source": f"系统属性:{key}"}

    # 将原先 6 次串行 `settings get` 合并为 1 次 adb shell 往返
    settings_script = (
        "for ns in secure global system; do "
        "for k in battery_health battery_soh; do "
        "v=$(settings get \"$ns\" \"$k\" 2>/dev/null); "
        f"echo \"{_SET_PREFIX}$ns:$k=$v\"; "
        "done; done"
    )
    rc, out, _ = adb.shell(settings_script, timeout=12)
    if rc == 0 and _SET_PREFIX in out:
        for line in out.splitlines():
            if not line.startswith(_SET_PREFIX):
                continue
            body = line[len(_SET_PREFIX):]
            meta, _, text = body.partition("=")
            text = text.strip()
            if not text or text.lower() == "null":
                continue
            val = _soh_from_value(text)
            if val is not None:
                ns, _, key = meta.partition(":")
                return {"value": val, "source": f"settings {ns} {key}"}

    # 将原先 4 次串行 `dumpsys <svc>` 合并为 1 次 adb shell 往返（先过滤含关键字的行减少传输）
    svcs = ("oplus_battery", "battery_health", "miui.battery", "vendor.battery")
    svc_script = (
        f"for s in {' '.join(svcs)}; do "
        f"echo \"{_SVC_PREFIX}$s\"; "
        "dumpsys \"$s\" 2>/dev/null | head -n 400; "
        "done"
    )
    rc, out, _ = adb.shell(svc_script, timeout=18)
    if rc == 0 and _SVC_PREFIX in out:
        cur_svc = ""
        buf: list[str] = []

        def _scan_buf(svc_name: str, lines_b: list[str]) -> dict | None:
            if not svc_name or not lines_b:
                return None
            joined = "\n".join(lines_b)
            # Ultra 修复：使用 finditer 而非 search，跳过 battery_health: 2 这类 Android 枚举值
            for found in _VENDOR_SOH_RE.finditer(joined):
                val = _soh_from_value(found.group(1))
                if val is not None:
                    return {"value": val, "source": f"dumpsys {svc_name}"}
            return None

        for line in out.splitlines():
            if line.startswith(_SVC_PREFIX):
                hit = _scan_buf(cur_svc, buf)
                if hit:
                    return hit
                cur_svc = line[len(_SVC_PREFIX):].strip()
                buf = []
            else:
                buf.append(line)
        hit = _scan_buf(cur_svc, buf)
        if hit:
            return hit

    return {}


def _device_dict_from_props(serial: str | None, props: dict[str, str]) -> dict:
    # Wireless ADB endpoints can change on every reconnect. Keep the transport
    # serial for ADB, and group history with the same USB handset when available.
    extra = {}
    if serial and (":" in serial or "._adb-tls-connect._tcp" in serial):
        stable = props.get("ro.serialno") or props.get("ro.boot.serialno")
        if stable and stable.lower() not in ("unknown", "null", "none", "0"):
            extra["history_serial"] = stable
    return {
        **extra,
        "serial": serial,
        "brand": props.get("ro.product.brand") or props.get("ro.product.vendor.brand") or props.get("ro.product.manufacturer", ""),
        "model": props.get("ro.product.model") or props.get("ro.product.vendor.model") or props.get("ro.product.system.model", ""),
        "market": (
            props.get("ro.product.marketname")
            or props.get("ro.config.marketing_name")
            or props.get("ro.product.odm.marketname")
            or ""
        ),
        "device": props.get("ro.product.device", ""),
        "android": props.get("ro.build.version.release", ""),
        "sdk": props.get("ro.build.version.sdk", ""),
        "build": props.get("ro.build.display.id", ""),
    }


def _parse_current_cmd_output(text: str) -> float | None:
    # A permission error may itself contain a UID or sequence number.
    return _current_ua(_strip_current_prefix(text))


def _strip_current_prefix(text):
    return re.sub(r"^current[ _](?:now|average|avg)\s*[:=]\s*", "", (text or "").strip(), flags=re.I)


def _current_command(text):
    value = _strip_current_prefix(text)
    ua = _current_ua(value)
    if ua is None:
        return {}
    return {"current_now": ua, "reading": value}


def _parse_batched_core(out: str) -> dict[str, str] | None:
    """拆分单次批处理 shell 输出；若缺少结尾哨兵返回 None 以触发传统回退。"""
    if not out or _BATCH_END not in out.splitlines():
        return None
    sections: dict[str, list[str]] = {}
    cur_key: str | None = None
    for line in out.splitlines():
        if line == _BATCH_END:
            break
        if line.startswith(_SEC_PREFIX):
            cur_key = line[len(_SEC_PREFIX):].strip()
            sections[cur_key] = []
        elif cur_key is not None:
            sections[cur_key].append(line)
    if "BATTERY" not in sections or "SYSFS" not in sections:
        return None
    return {k: "\n".join(v) for k, v in sections.items()}


def _parse_batched_sysfs(blob: str) -> tuple[dict[str, dict], dict[str, str]]:
    sysfs: dict[str, dict] = {}
    sysfs_status: dict[str, str] = {}
    cur_dir: str | None = None
    cur_lines: list[str] = []

    def _flush():
        if cur_dir is None:
            return
        vals, blocked, saw_kv = _parse_kv_sysfs_lines(cur_lines)
        st = _classify_sysfs_status(vals, blocked, saw_kv)
        if not vals and not blocked and _DIR_LOCKED in (line.strip() for line in cur_lines):
            # 目录整体不可列出且逐字段也拿不到值（SELinux/DAC 全拒绝）才记 denied；
            # 若有任一节点可读（如 ColorOS 的 charge_full 可读但 ls 非零），保留读数。
            sysfs_status[cur_dir] = "denied"
            return
        sysfs_status[cur_dir] = st
        if vals:
            sysfs[cur_dir] = vals

    for line in blob.splitlines():
        if line.startswith(_DIR_PREFIX):
            _flush()
            cand = line[len(_DIR_PREFIX):].strip().rstrip("/")
            cur_dir = cand if _is_safe_sysfs_dir(cand) else None
            cur_lines = []
        elif line.startswith(_OPLUS_PREFIX):
            _flush()
            cur_dir = None
            cur_lines = []
        elif cur_dir is not None:
            cur_lines.append(line)
    _flush()
    return sysfs, sysfs_status


def _parse_batched_oplus(blob: str) -> tuple[dict[str, str], str]:
    s = blob.strip()
    if not s or "__ABSENT__" in s:
        return {}, "absent"
    vals, blocked, saw_kv = _parse_kv_sysfs_lines(blob.splitlines())
    if vals and blocked:
        return vals, "partial"
    if vals:
        return vals, "readable"
    if blocked:
        return vals, "denied"
    return vals, ("empty" if saw_kv else "absent")


def _build_core_batch_script(
    include_getprop: bool,
    target_dirs: list[str] | None,
    include_oplus: bool,
    light: bool,
) -> str:
    fields_sh = _LIGHT_SYSFS_FIELDS_SH if light else _SYSFS_FIELDS_SH
    parts: list[str] = []
    if include_getprop:
        parts.append(f"echo {_SEC_PREFIX}GETPROP; getprop 2>/dev/null; echo \"__RC__=$?\"")
    parts.append(f"echo {_SEC_PREFIX}BATTERY; dumpsys battery 2>/dev/null; echo \"__RC__=$?\"")
    parts.append(f"echo {_SEC_PREFIX}PROPS; dumpsys batteryproperties 2>/dev/null; echo \"__RC__=$?\"")
    if not light:
        # Android Health HAL is optional. Old ROMs may reject the service or -t.
        parts.append(f"echo {_SEC_PREFIX}HAL; dumpsys -t 3 android.hardware.health.IHealth/default 2>/dev/null; echo __RC__=$?")
    parts.append(f"echo {_SEC_PREFIX}CURCMD; cmd battery get -f current_now 2>/dev/null; echo \"__RC__=$?\"")
    parts.append(f"echo {_SEC_PREFIX}AVGCMD; cmd battery get -f current_average 2>/dev/null; echo \"__RC__=$?\"")

    # sysfs 批量读取（使用 POSIX read -r 避免派生数百个 cat 进程）
    if target_dirs is not None:
        safe_q = " ".join(_sh_quote(d) for d in target_dirs if _is_safe_sysfs_dir(d))
        dir_iter = f"for d in {safe_q}; do" if safe_q else "for d in; do"
    else:
        dir_iter = (
            "for p in /sys/class/power_supply/*; do "
            "[ -e \"$p\" ] || [ -L \"$p\" ] || continue; "
            "d=${p##*/};"
        )
    parts.append(
        f"echo {_SEC_PREFIX}SYSFS; "
        f"{dir_iter} "
        f"echo \"{_DIR_PREFIX}$d\"; "
        # 不因目录列表部分报错而跳过逐字段读取：ColorOS 等 ROM 会列出部分节点但 ls 返回非零，
        # 而 charge_full / batt_soh / current_now 等单个节点仍可读（如 OPPO R15）。
        f"for f in {fields_sh}; do "
        "fp=\"/sys/class/power_supply/$d/$f\"; "
        "if [ -r \"$fp\" ]; then "
        "v=''; read -r v < \"$fp\" 2>/dev/null || v=$(cat \"$fp\" 2>/dev/null) || v=__DENIED__; "
        "echo \"$f=$v\"; "
        "elif [ -e \"$fp\" ] || [ -L \"$fp\" ]; then "
        "echo \"$f=__DENIED__\"; "
        "else echo \"$f=__MISSING__\"; fi; "
        "done; "
        + _uevent_script("/sys/class/power_supply/$d")
        + f"; if ! ls \"/sys/class/power_supply/$d\" >/dev/null 2>&1; then echo {_DIR_LOCKED}; fi"
        + "; done"
    )
    if include_oplus:
        q_op = _sh_quote(OPLUS_BATTERY_DIR)
        parts.append(
            f"echo {_SEC_PREFIX}OPLUS; "
            f"ob={q_op}; "
            "if [ ! -d \"$ob\" ]; then echo __ABSENT__; else "
            f"for f in {_OPLUS_FIELDS_SH}; do "
            "fp=\"$ob/$f\"; "
            "if [ -r \"$fp\" ]; then "
            "v=''; read -r v < \"$fp\" 2>/dev/null || v=$(cat \"$fp\" 2>/dev/null) || v=__DENIED__; "
            "echo \"$f=$v\"; "
            "elif [ -e \"$fp\" ] || [ -L \"$fp\" ]; then "
            "echo \"$f=__DENIED__\"; "
            "else echo \"$f=__MISSING__\"; fi; "
            "done; fi"
        )
    parts.append(f"echo {_BATCH_END}")
    return "; ".join(parts)


def _split_trailing_rc(blob: str) -> tuple[int, str]:
    if not blob:
        return (1, "")
    lines = blob.splitlines()
    if lines and lines[-1].startswith("__RC__="):
        rc_val = to_number(lines[-1][7:], int)
        return (rc_val if rc_val is not None else 0, "\n".join(lines[:-1]))
    return (0, blob)


def _collect_legacy_core(adb: Adb, record: dict) -> dict[str, str]:
    """当极老旧设备 shell 不支持批处理语法时的逐项安全回退路径。"""
    props: dict[str, str] = {}
    rc, out, err = adb.shell("getprop")
    if rc == 0:
        props = parse_getprop(out)
        record["device"] = _device_dict_from_props(adb.serial, props)
    else:
        record["device"] = {"serial": adb.serial} if adb.serial else {}
        record["errors"].append(f"读取系统属性失败：{err.strip()}")

    rc, out, err = adb.shell("dumpsys battery")
    record["battery_raw"] = parse_dumpsys_battery(out) if rc == 0 else {}
    if rc != 0:
        record["errors"].append(f"读取电池状态失败：{err.strip()}")

    rc, out, _ = adb.shell("dumpsys batteryproperties")
    record["properties_raw"] = parse_dumpsys_battery(out) if rc == 0 else {}

    record["battery_cmd"] = {}
    rc, out, _ = adb.shell("cmd battery get -f current_now", timeout=15)
    if rc == 0:
        record["battery_cmd"] = _current_command(out)
    if not record["battery_cmd"].get("current_now"):
        rc, out, _ = adb.shell("cmd battery get -f current_average", timeout=5)
        if rc == 0:
            record["battery_cmd"]["average"] = _current_command(out).get("reading")

    record["sysfs"] = {}
    record["sysfs_status"] = {}
    for directory in sysfs_dirs(adb):
        values, status = read_sysfs(adb, directory)
        record["sysfs_status"][directory] = status
        if values:
            record["sysfs"][directory] = values

    oplus_values, oplus_status = read_oplus_battery(adb)
    if oplus_values or oplus_status not in ("absent",):
        record["sysfs_status"]["oplus_chg"] = oplus_status
    if oplus_values:
        record["sysfs"]["oplus_chg"] = oplus_values
    return props


def collect(adb: Adb, light: bool = False, *, measurement: bool = False) -> dict:
    """采集一次完整快照（Ultra：单次批量 shell + 静态元数据缓存 + 并发慢探针）。

    light=True 时跳过广播遍历、SOH 深度探测与 batterystats 统计，并复用静态设备元数据与
    活跃 sysfs 目录提示，将每秒实时监控的 ADB 子进程开销从 15–22 次降至 1 次。
    """
    if measurement:
        light = True
    record: dict = {
        "collected_at": datetime.now().isoformat(timespec="seconds"),
        "errors": [],
        "notes": [],
    }
    props: dict[str, str] = {}
    cache_key = (adb.exe, adb.serial or "")
    now_mono = time.monotonic()

    cached_dev: dict | None = None
    cached_props: dict[str, str] | None = None
    cached_dirs: list[str] | None = None
    cached_has_oplus: bool | None = None
    if light:
        with _CACHE_LOCK:
            entry = _DEVICE_CACHE.get(cache_key)
            if entry:
                age = now_mono - entry.get("ts", 0.0)
                if age <= _DEVICE_CACHE_TTL_SEC and entry.get("device"):
                    cached_dev = dict(entry["device"])
                    cached_props = entry.get("props") or {}
                if age <= _SYSFS_HINT_TTL_SEC:
                    cached_dirs = entry.get("active_dirs")
                    cached_has_oplus = entry.get("has_oplus")

    include_getprop = not (light and cached_dev is not None)
    include_oplus = True if (not light or cached_has_oplus is not False) else False
    batch_script = _build_core_batch_script(
        include_getprop=include_getprop,
        target_dirs=cached_dirs if light else None,
        include_oplus=include_oplus,
        light=light,
    )
    rc_b, out_b, err_b = adb.shell(batch_script, timeout=30)
    if rc_b and re.search(r"offline|unauthorized|device .+not found|no devices|closed|超时|已取消|拒绝启动", err_b or "", re.I):
        raise RuntimeError(err_b.strip()[:220])
    sections = _parse_batched_core(out_b) if rc_b == 0 else None

    if sections is not None:
        if include_getprop:
            rc_g, gp_txt = _split_trailing_rc(sections.get("GETPROP", ""))
            if rc_g == 0 and gp_txt.strip():
                props = parse_getprop(gp_txt)
                record["device"] = _device_dict_from_props(adb.serial, props)
            else:
                record["device"] = {"serial": adb.serial} if adb.serial else {}
                record["errors"].append("读取系统属性失败：getprop 无有效输出")
        else:
            props = dict(cached_props or {})
            record["device"] = cached_dev or ({"serial": adb.serial} if adb.serial else {})

        rc_bat, bat_txt = _split_trailing_rc(sections.get("BATTERY", ""))
        record["battery_raw"] = parse_dumpsys_battery(bat_txt) if (rc_bat == 0 and bat_txt.strip()) else {}
        if not record["battery_raw"]:
            record["errors"].append(f"读取电池状态失败：{(err_b or 'dumpsys battery 异常').strip()}")

        rc_pr, pr_txt = _split_trailing_rc(sections.get("PROPS", ""))
        record["properties_raw"] = parse_dumpsys_battery(pr_txt) if rc_pr == 0 else {}
        if "HAL" in sections:
            rc_hal, hal_txt = _split_trailing_rc(sections["HAL"])
            if rc_hal == 0:
                # Whitelist fields and keep the source of each property.
                allowed = set(_BATTERY_KEYS.values()) | {"current", "level", "temperature", "voltage"}
                record["hal_raw"] = {k: v for k, v in parse_dumpsys_battery(hal_txt).items() if k in allowed}

        record["battery_cmd"] = {}
        rc_cur, cur_txt = _split_trailing_rc(sections.get("CURCMD", ""))
        if rc_cur == 0:
            record["battery_cmd"] = _current_command(cur_txt)
        rc_avg, avg_txt = _split_trailing_rc(sections.get("AVGCMD", ""))
        if rc_avg == 0:
            record["battery_cmd"]["average"] = _current_command(avg_txt).get("reading")

        sysfs_map, sysfs_st = _parse_batched_sysfs(sections.get("SYSFS", ""))
        record["sysfs"] = sysfs_map
        record["sysfs_status"] = sysfs_st

        oplus_present = False
        if include_oplus:
            op_vals, op_st = _parse_batched_oplus(sections.get("OPLUS", ""))
            if op_vals or op_st != "absent":
                record["sysfs_status"]["oplus_chg"] = op_st
                oplus_present = True
            if op_vals:
                record["sysfs"]["oplus_chg"] = op_vals

        # 更新静态设备元数据与活跃目录提示缓存
        if record["device"].get("model"):
            with _CACHE_LOCK:
                prev = _DEVICE_CACHE.get(cache_key) or {}
                active_dirs = (
                    sorted(_battery_nodes({k:v for k,v in sysfs_map.items() if k != "oplus_chg"}))
                    if not light or cached_dirs is None
                    else cached_dirs
                )
                _DEVICE_CACHE[cache_key] = {
                    "ts": now_mono if include_getprop else prev.get("ts", now_mono),
                    "device": dict(record["device"]),
                    "props": props if include_getprop else (prev.get("props") or {}),
                    "active_dirs": active_dirs or None,
                    "has_oplus": oplus_present if include_oplus else prev.get("has_oplus"),
                }
    else:
        # 批处理不可用时无缝回退至逐项安全读取（保证 100% 兼容老旧 ROM 与 Mock Adb）
        props = _collect_legacy_core(adb, record)
        if record["device"].get("model"):
            with _CACHE_LOCK:
                _DEVICE_CACHE[cache_key] = {
                    "ts": now_mono,
                    "device": dict(record["device"]),
                    "props": props,
                    "active_dirs": sorted(k for k in record["sysfs"] if k != "oplus_chg"),
                    "has_oplus": "oplus_chg" in record["sysfs_status"],
                }

    record["cycle_broadcast"] = None
    record["soh_probe"] = {}
    record["batterystats"] = {}

    if getattr(adb, "cancel_event", None) and adb.cancel_event.is_set():
        raise RuntimeError("已取消读取")
    if not light:
        cells = _battery_nodes(record["sysfs"])
        bat, attrs = record["battery_raw"], _properties(record)
        need_cycle = _resolve_cycles(bat, cells, record)[0] is None
        need_soh = _direct_soh(bat, attrs, cells)[0] is None
        need_stats = _capacity(bat, attrs, cells)[0] is None

        # 并发执行独立的慢速只读探针（最多 3 个轻量线程，显著压缩 USB 等待总时长）
        tasks: list[tuple[str, object]] = []
        if need_cycle:
            tasks.append(("cycle", lambda: read_cycle_count_broadcast(adb)))
        if need_soh:
            props_snap = props  # 已保证永远是 dict（修复 BUG-01 UnboundLocalError）
            pr_snap = record.get("properties_raw") or {}
            tasks.append(("soh", lambda: probe_system_soh(adb, props_snap, pr_snap)))
        if need_stats:
            def _fetch_stats():
                rc_s, out_s, _ = adb.shell(
                    "dumpsys batterystats --charged 2>/dev/null "
                    "| grep -iE 'Estimated battery capacity|learned battery capacity' | head -4",
                    timeout=45,
                )
                return out_s.strip() if (rc_s == 0 and out_s and out_s.strip()) else ""
            tasks.append(("stats", _fetch_stats))

        results: dict[str, object] = {}
        if len(tasks) == 1:
            name_t, fn_t = tasks[0]
            try:
                results[name_t] = fn_t()
            except Exception:
                results[name_t] = None
        elif len(tasks) > 1:
            threads: list[threading.Thread] = []

            def _run_probe(key_name: str, fn_call):
                try:
                    results[key_name] = fn_call()
                except Exception:
                    results[key_name] = None

            for name_t, fn_t in tasks:
                th = threading.Thread(target=_run_probe, args=(name_t, fn_t), daemon=True)
                th.start()
                threads.append(th)
            for th in threads:
                th.join()

        if "cycle" in results:
            record["cycle_broadcast"] = results["cycle"]
        if isinstance(results.get("soh"), dict):
            record["soh_probe"] = results["soh"]
        if results.get("stats"):
            record["batterystats"]["capacity_text"] = results["stats"]

    if measurement:
        return charge_sample(record, time.monotonic())
    reading = derive(record)
    if not any(reading.get(k) is not None for k in (
        "level_pct", "current_a", "temp_c", "voltage_v", "charge_full_mah",
        "cycles", "system_soh", "charge_counter_mah", "predicted_fcc"
    )):
        raise RuntimeError("没有有效的电池读数，请检查连接、USB 或无线调试授权和设备读取权限。")
    return record


# ────────────────────────────── 量纲归一与指标推导（核心公式 100% 保持一致） ──────────────────────────────


def mah_from(raw) -> float | None:
    """charge_full 系列多为微安时；极少数设备直接给毫安时，按数量级判断。"""
    value, unit = _quantity(raw)
    if value is None or unit not in ("", "mah", "uah", "ah"):
        return None
    if unit == "uah" or (not unit and value > 100000):
        value /= 1000
    elif unit == "ah":
        value *= 1000
    return value if 100 <= value <= 100000 else None


_QUANTITY_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*([a-zA-Zµμ°%]*)")


def _quantity(raw):
    """Parse the whole value so error messages and invalid suffixes cannot become readings."""
    if isinstance(raw, str):
        match = _QUANTITY_RE.fullmatch(raw.strip())
        if not match:
            return None, ""
        return to_number(match[1]), match[2].lower().replace("µ", "u").replace("μ", "u")
    return to_number(raw), ""


_ELECTRICAL_VALUE = re.compile(
    r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-Zµμ]+)?"
)


def _electrical_quantity(raw):
    if isinstance(raw, str):
        match = _ELECTRICAL_VALUE.fullmatch(raw.strip().replace("−", "-"))
        if not match:
            return None, ""
        label = match[2] or ""
        return to_number(match[1]), _electrical_unit(label) or label.lower()
    return to_number(raw), ""


def _current_ua(raw):
    value, unit = _electrical_quantity(raw)
    factor = {"": 1, "ua": 1, "ma": 1000, "a": 1000000}.get(unit)
    if value is not None and factor and abs(value * factor) <= 100_000_000:
        return value * factor
    return None


def _voltage_v(raw):
    value, unit = _electrical_quantity(raw)
    if value is None or value <= 0:
        return None
    divisor = {"v": 1, "mv": 1000, "uv": 1000000}.get(unit)
    if not unit:
        divisor = 1
        for scale in (1, 1000, 1000000):
            if 1 <= value / scale <= 20:
                divisor = scale
                break
    if divisor and 1 <= value / divisor <= 20:
        return value / divisor
    return None


def format_power_w(watts):
    if watts is None:
        return "—"
    magnitude = abs(watts)
    if 0 < magnitude < 0.001:
        return f"{watts * 1e6:.3g} µW"
    if 0 < magnitude < 0.01:
        return f"{watts * 1000:.3g} mW"
    return f"{watts:.2f} W"


def format_current_a(amps):
    if amps is None:
        return "—"
    if 0 < abs(amps) < 0.001:
        return f"{amps * 1e6:+.3g} µA"
    return f"{amps * 1000:+.0f} mA"


class CounterCurrentEstimator:
    """没有直接电流读数时，用剩余电量计数（Charge counter）的滑动变化估算充电平均电流。

    电量计常按数秒间隔阶跃更新，所以这里只给约 30 秒窗口的线性回归均值，
    必须由界面明确标注为估算，不参与评级、SOH 或一次性体检结论。
    """

    def __init__(self, window: float = 30.0, min_span: float = 12.0, max_abs_a: float = 30.0):
        self.window = max(5.0, float(window))
        self.min_span = min(self.window, max(1.0, float(min_span)))
        self.max_abs_a = float(max_abs_a)
        self._points: deque[tuple[float, float]] = deque()

    def reset(self) -> None:
        self._points.clear()

    def sample(self, ts: float, counter_mah, *, charging: bool) -> float | None:
        """输入一次时间戳、剩余电量（mAh）与充电状态，返回估算电流（A）或 None。"""
        if not charging or counter_mah is None:
            self.reset()
            return None
        try:
            now = float(ts)
            value = float(counter_mah)
        except (TypeError, ValueError):
            self.reset()
            return None
        if not (math.isfinite(now) and math.isfinite(value)) or value <= 0:
            self.reset()
            return None
        points = self._points
        if points and (now < points[-1][0] or now - points[-1][0] > self.window * 1.5):
            points.clear()
        if points and abs(now - points[-1][0]) <= 1e-6:
            points[-1] = (now, value)
        else:
            points.append((now, value))
        cutoff = now - self.window
        while points and points[0][0] < cutoff:
            points.popleft()
        if len(points) < 3:
            return None
        span = points[-1][0] - points[0][0]
        if span < self.min_span:
            return None
        if points[-1][1] == points[0][1] and span < self.window:
            # 电量计尚未变化：可能尚未跨过更新间隔，等有变化或覆盖满窗口再给结论。
            return None
        n = len(points)
        mean_t = sum(p[0] for p in points) / n
        mean_c = sum(p[1] for p in points) / n
        denom = sum((p[0] - mean_t) ** 2 for p in points)
        if denom <= 0:
            return None
        slope_mah_per_s = sum((p[0] - mean_t) * (p[1] - mean_c) for p in points) / denom
        amps = slope_mah_per_s * 3.6  # 1 mAh/s = 3.6 A
        if not math.isfinite(amps) or abs(amps) > self.max_abs_a:
            return None
        return amps


def apply_estimated_current(report: dict, current_a) -> dict:
    """把实时监控的电荷计估算写入报告；已有直接电流读数时不覆盖。"""
    if current_a is None or report.get("current_a") is not None:
        return report
    try:
        amps = float(current_a)
    except (TypeError, ValueError):
        return report
    if not math.isfinite(amps):
        return report
    voltage = report.get("power_voltage_v")
    if voltage is None:
        voltage = report.get("voltage_v")
    report["current_a"] = amps
    report["power_w"] = abs(amps) * voltage if voltage else None
    report["current_estimated"] = True
    sources = report.setdefault("sources", {})
    sources["current_a"] = "电荷计均流估算（约 30 秒）"
    if report["power_w"] is not None:
        series = report.get("series_cells") or 1
        sources["power_w"] = ("估算电流绝对值 × 电压" if series <= 1
                              else f"估算电流绝对值 × 双电芯电压（单节 × {series}）")
    notes = report.setdefault("notes", [])
    notes[:] = [n for n in notes if not (
        n.startswith("系统未提供有效的电流读数") or n.startswith("系统未向 ADB 开放瞬时电流"))]
    msg = "实时监控按剩余电量计数（Charge counter）约 30 秒的变化估算平均电流与功率；不是瞬时读数，仅供参考。"
    if msg not in notes:
        notes.append(msg)
    return report


def _temperature_c(raw):
    value, unit = _quantity(raw)
    if value is None:
        return None
    divisor = {"c": 1, "°c": 1, "mc": 1000}.get(unit)
    if not unit:
        # Classic batteryproperties sometimes uses decimal Celsius (e.g. 28.0).
        decimal_c = "." in str(raw) and abs(value) <= 100
        divisor = 1000 if abs(value) > 1500 else 1 if decimal_c else 10
    if divisor and -80 <= value / divisor <= 150:
        return round(value / divisor, 1)
    return None


def _percent(raw, scale=100):
    value, unit = _quantity(raw)
    if unit == "%":
        scale = 100
    if value is not None and unit in ("", "%") and 0 <= value <= scale:
        return round(value / scale * 100, 1)
    return None


def normalize_counter(raw, level_pct) -> float | None:
    """把电荷量统一到微安时。"""
    value, unit = _quantity(raw)
    if value is None or value <= 0 or unit not in ("", "mah", "uah"):
        return None
    if unit == "mah":
        value *= 1000
    if value > 100_000_000:
        return None
    if unit:
        return value
    lvl = to_number(level_pct, float)
    if not lvl or lvl < 10.0:
        return value

    ratio = lvl / 100.0
    as_micro = (value / 1000.0) / ratio
    as_milli = value / ratio

    micro_ok = 100.0 <= as_micro <= 100000.0
    milli_ok = 100.0 <= as_milli <= 100000.0

    if micro_ok and not milli_ok:
        return value
    if milli_ok and not micro_ok:
        return value * 1000.0
    if micro_ok and milli_ok:
        return value if abs(as_micro - 5000.0) <= abs(as_milli - 5000.0) else value * 1000.0
    return None


def pick(sysfs: dict, field: str) -> tuple[str, str] | tuple[None, None]:
    """在多个 power_supply 目录中按 battery → bms → 其他(字典序) 的顺序找字段。"""
    if not sysfs:
        return (None, None)
    # O(1) 热路径：绝大多数有效字段位于 battery 或 bms
    grp_bat = sysfs.get("battery")
    if grp_bat and field in grp_bat:
        return (grp_bat[field], "battery")
    grp_bms = sysfs.get("bms")
    if grp_bms and field in grp_bms:
        return (grp_bms[field], "bms")
    for name in sorted(k for k in sysfs if k not in ("battery", "bms")):
        grp = sysfs[name]
        if grp and field in grp:
            return (grp[field], name)
    return (None, None)


def _battery_nodes(sysfs: dict) -> dict:
    """Filter out USB/charger/wireless supply rails and unrelated HID batteries."""
    nodes = {}
    order = ("battery", "bms", "oplus_chg")
    for name in (*order, *sorted(set(sysfs).difference(order))):
        group = sysfs.get(name)
        if not isinstance(group, dict) or not group:
            continue
        lower = name.lower()
        if lower.startswith(("usb", "ac", "dc", "wireless", "wpc", "hid-", "charger", "psu_")):
            continue
        if str(group.get("type") or "").lower() in ("usb", "usb_pd", "wireless", "mains", "usb_dcp"):
            continue
        if (name in order or str(group.get("type") or "").lower() in ("battery", "bms", "ups")
                or any(key in lower for key in ("batt", "bms", "gauge", "bq", "-fg"))
                or any(key in group for key in ("charge_full", "battery_fcc", "batt_fcc"))):
            nodes[name] = group
    return nodes


def _nodes(sysfs, *fields):
    for field in fields:
        for name, group in sysfs.items():
            if field in group:
                value = group[field]
                unit = _NODE_UNITS.get(field)
                if unit:
                    reading = _ELECTRICAL_VALUE.fullmatch(str(value).strip())
                    if reading and reading[2] is None:
                        value = f"{value} {unit}"
                yield f"内核节点 {name}/{field}", value


def _first_valid(convert, candidates):
    for source, raw in candidates:
        value = convert(raw)
        if value is not None:
            return value, source
    return None, ""


def _services(raw, props, key):
    return (("系统框架", raw.get(key)), ("电池属性", props.get(key)),
            ("健康服务", (props.get("_hal") or {}).get(key)))


def _battery_current(record, raw, props, sysfs):
    cmd = record.get("battery_cmd") or {}
    oplus_device = "oplus_chg" in (record.get("sysfs_status") or {})
    instant = (
        *_services(raw, props, "current now"), ("电池属性", props.get("current_now")),
        *_nodes(sysfs, "current_now_ua", "batt_current_ua_now", "current_now_ma", "current_now"),
        ("电池命令", cmd.get("reading", cmd.get("current_now"))),
        *_services(raw, props, "current"),
        ("厂商电池服务", raw.get("vendor battery current")),
    )
    average = (
        *((src + " · 平均电流", value) for src, value in _services(raw, props, "current average")),
        *_nodes(sysfs, "current_avg_ua", "batt_current_ua_avg", "current_avg_ma", "current_avg"),
        ("电池命令 · 平均电流", cmd.get("average")),
    )
    for readings in (instant, average):
        best = (0, None, "")
        for source, raw_value in readings:
            ua = _current_ua(raw_value)
            if ua is None:
                continue
            _, unit = _electrical_quantity(raw_value)
            vendor = source == "厂商电池服务"
            if ua == 0:
                if vendor and not unit:
                    continue
                score = 1
            elif unit:
                score = 5
            elif (oplus_device and source.startswith("内核节点")
                  and source.endswith("/current_now") and 20 <= abs(ua) <= 20000):
                # 欧加系（一加/OPPO/realme）内核 current_now 以 mA 计；仅作兜底，
                # 优先级低于系统框架/厂商字段的毫安推定与带单位读数。
                ua *= 1000
                source += " · 毫安推定"
                score = 2
            elif not source.startswith(("健康服务", "内核节点")) and 20 <= abs(ua) <= 20000:
                # Some ROMs return bare milliamps even through BatteryService.
                # A labelled value or a normal-scale microamp source wins.
                ua *= 1000
                source += " · 毫安推定"
                score = 3
            else:
                score = 4 if abs(ua) > 20000 or source.startswith("健康服务") else 2
            if score > best[0]:
                best = score, ua, source
        if best[1] is not None:
            return best[1], best[2]
    return None, ""


def _properties(record):
    return {**(record.get("properties_raw") or {}), "_hal": record.get("hal_raw") or {}}


def _capacity(raw, props, sysfs):
    for source, fields in (("sysfs", ("charge_full",)), ("oplus", ("battery_fcc", "batt_fcc"))):
        value, origin = _first_valid(mah_from, _nodes(sysfs, *fields))
        if value is not None:
            node = origin.split(" ", 1)[1].split("/", 1)[0]
            return value, source, node, origin
    value, origin = _first_valid(mah_from, _services(raw, props, "full charge"))
    return value, "framework" if value is not None else "none", "", origin


def _resolve_cycles(raw: dict, sysfs: dict, record: dict) -> tuple[int | None, str]:
    def valid_count(value):
        number = to_number(value, int)
        return number if number is not None and 0 <= number <= 1_000_000 else None

    value, origin = _first_valid(valid_count, (
        ("手动录入", record.get("manual_cycles")),
        *_services(raw, _properties(record), "cycle count"),
        *_nodes(sysfs, "cycle_count", "battery_cycle"),
        ("系统广播", record.get("cycle_broadcast")),
    ))
    return value, "内核节点" if origin.startswith("内核节点") else origin


def _direct_soh(raw, props, sysfs):
    value, source = _first_valid(_sysfs_soh_from_value, _nodes(
        sysfs, "batt_soh", "battery_soh", "soh", "batt_asoc"
    ))
    if value is not None:
        return value, source
    return _first_valid(_soh_from_value, _services(raw, props, "soh"))


_STATUS_CODES = {"unknown": 1, "charging": 2, "discharging": 3, "not charging": 4, "full": 5}
_HEALTH_CODES = {
    "unknown": 1, "good": 2, "overheat": 3, "dead": 4, "over voltage": 5,
    "unspecified failure": 6, "cold": 7,
}


def _code(raw, names):
    number = to_number(raw, int)
    if number in names.values():
        return number
    return names.get(str(raw).strip().lower().replace("_", " "))


def _level_status(raw, props, sysfs, sources):
    scale = _positive_finite(raw.get("scale")) or 100
    level_pct, sources["level_pct"] = _first_valid(lambda x: x, (
        ("系统框架", _percent(raw.get("level"), scale)),
        ("电池属性", _percent(props.get("level"), _positive_finite(props.get("scale")) or 100)),
        ("健康服务", _percent(props["_hal"].get("level"))),
        *((key, _percent(v)) for key, v in _nodes(sysfs, "capacity")),
    ))
    status_code, sources["status_code"] = _first_valid(
        lambda x: _code(x, _STATUS_CODES), (*_services(raw, props, "status"), *_nodes(sysfs, "status")))
    return level_pct, status_code


def _counter_uah(raw, props, sysfs, level_pct, sources):
    counter_ua, sources["charge_counter_mah"] = _first_valid(
        lambda x: normalize_counter(x, level_pct),
        (*_services(raw, props, "charge counter"), *_nodes(sysfs, "charge_counter", "battery_rm")))
    return counter_ua


def charge_sample(record, now):
    """测容专用快照。保留原始电荷量精度，不经过 FCC 一致性筛选或均流反推。"""
    raw = record.get("battery_raw") or {}
    props = _properties(record)
    nodes = _battery_nodes(record.get("sysfs") or {})
    sources = {}
    level, status = _level_status(raw, props, nodes, sources)
    counter = _counter_uah(raw, props, nodes, level, sources)
    current, sources["current_a"] = _battery_current(record, raw, props, nodes)
    temp, sources["temp_c"] = _first_valid(_temperature_c, (
        *_services(raw, props, "temperature"), *_nodes(nodes, "temp")))
    return {
        "device": record.get("device") or {}, "ts": now, "sources": sources, "temp_c": temp,
        "simulated": str(raw.get("updates stopped", "")).lower() in ("true", "1"),
        "level_pct": level, "status_code": status,
        "charge_counter_mah": counter / 1000 if counter is not None else None,
        "current_a": current / 1_000_000 if current is not None else None,
    }


class ChargeSession:
    """单次连续测容。电荷计和电流积分始终各自从起点计算，不拼接累计量。"""

    MIN_GAIN = 3
    MIN_SECONDS = 30
    MIN_SAMPLES = 10
    SAVE_GAIN = 10
    SAVE_SECONDS = 120
    SAVE_SAMPLES = 30
    MAX_GAP = 20
    MAX_DURATION = 12 * 3600
    COUNTER = "电量计差值"
    CURRENT = "电流积分"

    def __init__(self, basis, factor=1, *, target=100, basis_kind="典型", cells=1):
        if not 100 <= (_positive_finite(basis) or 0) <= 100000 or factor not in (1, 2):
            raise ValueError("请核对容量基准与电量计倍率")
        if target not in (80, 90, 100) or basis_kind not in ("典型", "额定"):
            raise ValueError("请核对测容目标和容量口径")
        self.basis = float(basis)
        self.basis_kind = basis_kind
        self.cells = normalize_cells(cells)
        self.current_factor = factor
        self.raw_disagreement = None
        self.preview = False
        self.factor = factor
        self.target = target
        self.run_id = os.urandom(12).hex()
        self.first = self.last = None
        self.elapsed = self.gain = self.net = self.max_gap = 0.0
        self.peak_temp = self.capacity = self.health = None
        self.counter_net = self.current_net = self.disagreement = None
        self.method = self.warning = self.stop_reason = ""
        self.quality = "待采样"
        self.complete = False
        self._integral = self._absolute = 0.0
        self._direction = 0
        self._counter_ok = self._current_ok = True
        self._independent_levels = set()
        self._last_change = None
        self._points = []
        self._edges = []
        self._fit_key = None
        self.fit_count = 0
        self.spread = None

    @property
    def count(self):
        return len(self._points)

    @property
    def eligible(self):
        return (self.health is not None and not self.preview and not self.warning
                and (not self.stop_reason or self.complete))

    @property
    def aligned(self):
        return self.current_factor != self.factor

    @property
    def remaining(self):
        """即时反馈只列出仍需满足的条件，避免显示无依据的剩余时间。"""
        later = self.preview
        gain = self.SAVE_GAIN if later else self.MIN_GAIN
        seconds = self.SAVE_SECONDS if later else self.MIN_SECONDS
        samples = self.SAVE_SAMPLES if later else self.MIN_SAMPLES
        steps = []
        if self.gain < gain:
            steps.append(f"电量再升 {gain-self.gain:g} 个百分点")
        if self.elapsed < seconds:
            steps.append(f"再充 {math.ceil(seconds-self.elapsed)} 秒")
        if self.count < samples:
            steps.append(f"再采 {samples-self.count} 次")
        return "，".join(steps)

    def _compare(self, independent, current_valid):
        """Only compare like units. Do not infer the counter scale or change the primary estimate."""
        self.disagreement = self.raw_disagreement = None
        self.current_factor = self.factor
        if not (independent and self._counter_ok and current_valid and self.counter_net > 0
                and self.gain >= self.MIN_GAIN):
            return
        counter, current = self.counter_net, self.current_net
        self.raw_disagreement = abs(counter - current) / max(counter, current) * 100
        self.disagreement = self.raw_disagreement
        if self.cells != 2 or self.raw_disagreement < 15:
            return
        # ×1 代表电量计已合计，只有电流可能需 ×2。×2 则检查电流是否已经合计。
        alternative = 2 if self.factor == 1 else 1
        corrected = self._integral * self._direction * alternative
        if abs(corrected / counter - 1) > 0.06 or len(self._edges) < 3:
            return
        # Three non-overlapping charge windows guard against coincidental whole-run ratios.
        n = self.count - 1
        for i in range(3):
            a, b = self._points[n*i//3], self._points[n*(i+1)//3]
            dq = (b[5] - a[5]) * self.factor
            di = (b[6] - a[6]) * self._direction * alternative
            if dq <= 0 or di <= 0 or abs(di/dq - 1) > 0.12:
                return
        self.current_factor = alternative
        self.current_net = corrected
        self.disagreement = abs(counter - corrected) / max(counter, corrected) * 100

    def curve(self, method=None):
        # Keep every original point for CSV. Thin only the visible line, preserving its end.
        counter = (method or self.method) == self.COUNTER
        step = max(1, math.ceil(self.count / 1500))
        rows = self._points[:-1:step] + self._points[-1:]
        return [(row[0], row[5] * self.factor if counter else row[6] * self._direction * self.current_factor)
                for row in rows]

    def _observe(self, sample, prev, dt, step, counter, amps):
        """累计有符号电流。先按瞬时方向预览，电量上涨后以整段净流向确定正负。"""
        self._counter_ok &= counter is not None
        self._current_ok &= amps is not None and abs(amps) <= 30 and not sample.get("current_estimated")
        if prev:
            src, old = sample.get("sources", {}), prev.get("sources", {})
            self._counter_ok &= src.get("charge_counter_mah") == old.get("charge_counter_mah")
            self._current_ok &= src.get("current_a") == old.get("current_a")
            if self._current_ok:
                old_amps = prev["current_a"]
                self._integral += (amps + old_amps) * dt / 7.2
                self._absolute += (abs(amps) + abs(old_amps)) * dt / 7.2
            if self._counter_ok:
                jump = (counter - prev["charge_counter_mah"]) * self.factor
                self._counter_ok = -0.01 * self.basis <= jump <= self.basis * 0.03 + dt * 30 / 3.6
                if step == 0 and jump >= 0.1:
                    self._independent_levels.add(int(sample["level_pct"]))
                    self._last_change = sample["level_pct"]
        if self._current_ok:
            if self.gain + step >= 2 and self._integral:
                self._direction = 1 if self._integral > 0 else -1
            elif not self._direction and abs(amps) >= 0.02:
                self._direction = 1 if amps > 0 else -1

    def _fit(self, use_counter):
        """Median of long-span slopes between SOC crossings, ignoring partial endpoints."""
        key = (len(self._edges), use_counter, self._direction, int(self.gain))
        if self._fit_key == key:
            return self._fit_value
        self._fit_key = key
        column = 1 if use_counter else 2
        scale = 100 * self.factor * (1 if use_counter else self._direction)
        # Short estimates are deliberately provisional. Keep the original long-span fit.
        span = max(2, int(self.gain) / 2)
        slopes = []
        for i, end in enumerate(self._edges):
            for j in range(i):
                start = self._edges[j]
                ds = end[0] - start[0]
                if ds < span:
                    break
                slopes.append((end[column] - start[column]) * scale / ds)
        self.fit_count = len(slopes)
        self._fit_value = self.spread = None
        if slopes:
            slopes.sort()
            self._fit_value = median(slopes)
            if self._fit_value > 0:
                k = len(slopes) // 10
                self.spread = 100 * (slopes[-1-k] - slopes[k]) / self._fit_value
        return self._fit_value

    def _evaluate(self, use_counter, independent, current_valid):
        self.capacity = self.health = None
        self.quality = "采集中"
        self.preview = False
        self.warning = ""
        if self.gain < self.MIN_GAIN or self.elapsed < self.MIN_SECONDS or self.count < self.MIN_SAMPLES:
            return
        self.quality = "需复测"
        capacity = self._fit(use_counter)
        if use_counter and not independent:
            self.warning = "电量计停滞或仅随百分比跳变，缺少连续电流，无法独立测容。"
            return
        if not use_counter and not current_valid:
            self.warning = "电流过小或正负交替频繁，无法确认净充电方向。"
            return
        if self.disagreement is not None and self.disagreement >= 15:
            q = self.counter_net * 100 / self.gain
            i = self.current_net * 100 / self.gain
            self.warning = f"两路冲突，整段折算分别约 {q:.0f} 和 {i:.0f} mAh。请核对电芯和倍率。"
            return
        if capacity is None:
            self.warning = "等待更多电量变化，暂时无法估算。"
            return
        health = capacity / self.basis * 100
        if not 20 <= health <= 120 or self.net <= 0:
            self.warning = "估算超出合理范围，请核对容量基准、电芯口径和手机读数。"
            return
        # Endpoints may each be partial SOC buckets. Only penalize error outside ±1 pp.
        expected_gain = self.net * 100 / capacity
        endpoint_error = max(0, abs(expected_gain-self.gain) - 1) / self.gain * 100
        if self.spread >= 20 or endpoint_error >= 15:
            self.warning = "不同充电区间的结果波动过大，建议息屏后重新测量。"
            return
        self.capacity, self.health = capacity, health
        self.preview = (self.gain < self.SAVE_GAIN or self.elapsed < self.SAVE_SECONDS
                        or self.count < self.SAVE_SAMPLES or self.fit_count < 10)
        if health > 105:
            self.warning = "估算超过 105%，请核对基准和电芯口径后复测。"
        elif self.peak_temp is not None and self.peak_temp >= 40:
            self.warning = "测量期间温度偏高，请待手机冷却后复测。"
        elif (self.disagreement or 0) >= 8 or self.spread >= 10 or endpoint_error >= 8:
            self.warning = "不同区间或两路读数存在偏差，建议在相同条件下复测。"
        elif self.max_gap > 10 and not use_counter:
            self.warning = "电流采样间隔偏长，积分误差可能增大。"
        elif not use_counter and "推定" in self.last.get("sources", {}).get("current_a", ""):
            self.warning = "电流单位由系统读数推定，建议核实单位后复测。"
        if self.warning:
            self.quality = "仅供参考"
        elif self.preview:
            self.quality = "快速初估"
        elif self.aligned:
            self.quality = "倍率换算"
        else:
            self.quality = "双路吻合" if self.disagreement is not None else "单路稳定"

    def add(self, sample):
        if self.stop_reason:
            return
        level, ts = to_number(sample.get("level_pct")), to_number(sample.get("ts"))
        status = sample.get("status_code")
        temp = to_number(sample.get("temp_c"))
        if sample.get("simulated"):
            self.stop_reason = "手机正在模拟电池状态，请恢复真实读数后重测。"
            return
        if level is None or not 0 <= level <= 100 or ts is None:
            self.stop_reason = "电量或采样时间缺失，请检查设备连接。"
            return
        if temp is not None and temp >= 45:
            self.peak_temp = temp
            self.stop_reason = f"电池温度 {temp:g} °C，已停止测容。请检查手机并及时断开充电器。"
            self.capacity = self.health = None
            self.quality = "温度过高"
            self.warning = ""
            return
        prev = self.last
        full = status == 5 or level == 100
        if status != 2 and not (prev and status == 5):
            self.stop_reason = "手机未在充电，请连接电源后重新开始。"
            return
        if not prev and (full or self.target - level < self.MIN_GAIN):
            self.stop_reason = f"当前电量到 {self.target}% 不足 {self.MIN_GAIN} 个百分点，请调整目标或改日从低电量开始。"
            return
        dt = step = 0.0
        if prev:
            dt = ts - prev["ts"]
            if dt <= 0 or dt > self.MAX_GAP:
                self.stop_reason = "采样中断或电脑休眠，已保留中断前的数据，请重新测试。"
                return
            if ts - self.first["ts"] > self.MAX_DURATION:
                self.stop_reason = "单次测容已达 12 小时上限，请检查充电状态。"
                return
            if sample.get("device") != prev.get("device"):
                self.stop_reason = "设备信息发生变化，请重新连接后测试。"
                return
            src, old = sample.get("sources", {}), prev.get("sources", {})
            step = round(level - prev["level_pct"], 1)
            if step < 0 or step > 3 or src.get("level_pct") != old.get("level_pct"):
                self.stop_reason = "电量回落、跳变或来源改变，请保持稳定充电后重测。"
                return

        counter = _positive_finite(sample.get("charge_counter_mah"))
        amps = to_number(sample.get("current_a"))
        sample = dict(sample, ts=ts, level_pct=level, current_a=amps, charge_counter_mah=counter)
        self._observe(sample, prev, dt, step, counter, amps)
        if not self._counter_ok and not self._current_ok:
            self.stop_reason = "未取得连续有效的电量计或电池电流，无法测容。请在读取诊断中检查权限。"
            return
        if not prev:
            self.first = sample
        self.last = sample
        self.max_gap = max(self.max_gap, dt)
        if temp is not None:
            self.peak_temp = temp if self.peak_temp is None else max(self.peak_temp, temp)
        self.elapsed = ts - self.first["ts"]
        self.gain = round(level - self.first["level_pct"], 1)
        delta = counter - self.first["charge_counter_mah"] if self._counter_ok else 0.0
        if 0 < step <= 1 and level < 100:
            # 取跳字前后两次采样的中点。高分辨率电量每约 1 个百分点保留一个锚点。
            middle = level - step/2
            if not self._edges or middle >= self._edges[-1][0] + 0.99:
                last = self._points[-1]
                self._edges.append((middle, (last[5]+delta)/2, (last[6]+self._integral)/2))
        self._points.append((self.elapsed, level, temp, counter, amps, delta, self._integral,
                             self._counter_ok, self._current_ok))
        self.counter_net = delta * self.factor if self._counter_ok else None
        self.current_net = self._integral * self._direction * self.factor if self._current_ok else None
        independent = (len(self._independent_levels) >= 3 and level - self._last_change <= 4)
        current_valid = (self._current_ok and self.current_net > 0
                         and abs(self._integral) >= 0.6 * self._absolute)
        use_counter = self._counter_ok and (independent or self.gain < self.MIN_GAIN or not current_valid)
        self.method = self.COUNTER if use_counter else self.CURRENT
        self.net = self.counter_net if use_counter else self.current_net
        self._compare(independent, current_valid)
        self._evaluate(use_counter, independent, current_valid)
        if full or level >= self.target:
            self.complete = True
            self.stop_reason = "手机已报满电，测容结束。" if full else f"已达到 {self.target}% 目标，测容结束。"

    def export_csv(self, path, *, demo=False, interrupted=False):
        """Export one run, excluding device identifiers and wall-clock timestamps."""
        dest = Path(path)
        if not self.count or dest.suffix.lower() != ".csv":
            raise ValueError("请先采样并选择 CSV 文件。")
        if dest.resolve() == HISTORY_CSV.resolve() or (dest.exists() and HISTORY_CSV.exists()
                                                      and dest.samefile(HISTORY_CSV)):
            raise ValueError("不能覆盖概览历史文件，请另选文件。")
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["数据类型", "时间_s", "电量_pct", "温度_C", "计量值_mAh", "电流_A",
                         "电量计累计_mAh", "电流积分累计_mAh", "本轮采用", "倍率", "基准口径", "基准_mAh",
                         "目标_pct", "本轮状态", "本轮区间数", "本轮双路差异_pct", "本轮估算容量_mAh",
                         "本轮估算健康度_pct", "提示", "电流倍率", "原始双路差异_pct", "快速初估"])
        label = "演示" if demo else "实测"
        status = "中断前数据" if interrupted or (self.stop_reason and not self.complete) else self.quality
        for elapsed, level, temp, counter, amps, delta, integral, has_counter, has_current in self._points:
            writer.writerow([label, round(elapsed, 3), level, temp, counter, amps,
                             round(delta * self.factor, 4) if has_counter else None,
                             round(integral * self._direction * self.current_factor, 4) if has_current else None,
                             self.method, self.factor, self.basis_kind, self.basis, self.target, status,
                             self.fit_count, round(self.disagreement, 2) if self.disagreement is not None else None,
                             round(self.capacity, 1) if self.capacity else None,
                             round(self.health, 2) if self.health else None, self.stop_reason + self.warning,
                             self.current_factor,
                             round(self.raw_disagreement, 2) if self.raw_disagreement is not None else None,
                             "是" if self.preview else "否"])
        _write_text_atomic(dest, out.getvalue(), encoding="utf-8-sig")


def measurement_results(session, *, save=False):
    """Explicit opt-in. Retain the last five comparable summaries, never raw samples."""
    if not session.first:
        return []
    dev = session.first.get("device") or {}
    identity = device_identity(dev.get("model"), dev.get("history_serial") or dev.get("serial"))
    if not identity:
        if save:
            raise ValueError("缺少设备标识，无法保存复测。")
        return []
    key = f"{identity['id']}/{session.basis_kind}/{session.basis}/{session.factor}/{session.method}"
    name = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    path = DATA_DIR / "measurements" / (name + ".json")
    try:
        rows = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        rows = []
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("id"), str)
        and 20 <= (to_number(row.get("health")) or 0) <= 120
        and isinstance(row.get("date"), str) for row in rows
    ):
        raise ValueError("复测文件格式异常，请检查本地数据。")
    if save and not any(row["id"] == session.run_id for row in rows):
        if not session.eligible:
            raise ValueError("需要电量上升 10 个百分点、2 分钟、30 次采样及 10 个有效区间，且无异常。")
        rows.append({"id": session.run_id, "date": datetime.now().strftime("%Y-%m-%d"),
                     "health": round(session.health, 3), "gain": session.gain})
        _write_text_atomic(path, json.dumps(rows[-5:], ensure_ascii=False, indent=2))
    return rows[-5:]


def derive(
    record: dict,
    design_override: float | None = None,
    typical_override: float | None = None,
    *,
    test_conditions_confirmed: bool = False,
    cells: int = 1,
) -> dict:
    """把原始快照换算成可读指标，并标注每个数字的可信度。

    cells 仅用于实时监控/功率的端电压换算：1=单电芯，2=串联双电芯（单节电压 ×2）。
    它不参与 FCC、SOH、容量基准、双电芯容量折算或评级逻辑。
    """
    raw = record.get("battery_raw") or {}
    props = _properties(record)
    sysfs = _battery_nodes(record.get("sysfs") or {})
    dev_in = record.get("device") or {}
    notes: list[str] = []
    sources = {}
    simulated = str(raw.get("updates stopped", "")).lower() in ("true", "1")
    if simulated:
        notes.append("系统正在模拟电池状态。本次只供排查，不评级，也不写入历史。")
    level_pct, status_code = _level_status(raw, props, sysfs, sources)
    health_code, sources["health_code"] = _first_valid(
        lambda x: _code(x, _HEALTH_CODES), (*_services(raw, props, "health"), *_nodes(sysfs, "health")))

    near_full_charging = bool(
        status_code == 2 and level_pct is not None and 99 <= level_pct < 100
    )
    is_full = level_pct == 100 or (status_code == 5 and level_pct is None)
    test_conditions_confirmed = bool(test_conditions_confirmed and is_full and not simulated)
    if is_full and not test_conditions_confirmed and not simulated:
        notes.append("电量显示 100% 或系统上报满电，仍需确认加充和息屏静置。刚到 100% 时，FCC 和 SOH 的误差可能较大，本次仅作参考。")
    elif near_full_charging:
        notes.append("电量接近 100%，系统仍在充电。FCC 在该区间可能波动，SOH 仅作参考，不参与评级。")

    temp_c, sources["temp_c"] = _first_valid(_temperature_c, (
        *_services(raw, props, "temperature"), *_nodes(sysfs, "temp")))
    voltage_v, sources["voltage_v"] = _first_valid(_voltage_v, (
        *_nodes(sysfs, "voltage_now_uv", "voltage_now_mv", "voltage_now", "vbat_mv"),
        *_services(raw, props, "voltage")))
    current_ua, sources["current_a"] = _battery_current(record, raw, props, sysfs)
    current_a = current_ua / 1000000.0 if current_ua is not None else None
    no_current = current_a is None
    try:
        cell_choice = int(cells)
    except (TypeError, ValueError):
        cell_choice = 1
    if cell_choice not in (1, 2):
        cell_choice = 1
    series_cells = cell_choice if (cell_choice == 2 and voltage_v is not None and voltage_v <= 5.6) else 1
    power_voltage_v = voltage_v * series_cells if voltage_v is not None else None
    power_w = abs(current_a) * power_voltage_v if power_voltage_v and not no_current else None
    if power_w is not None:
        sources["power_w"] = ("电流绝对值 × 电压" if series_cells == 1
                              else f"电流绝对值 × 双电芯电压（单节 × {series_cells}）")
    if series_cells > 1 and current_a is not None:
        notes.append(
            "已选择串联双电芯：系统仅上报单节电压，电池端功率按 |电流| × 单节电压 × 2 计算，"
            "不含充电器转换损耗。该选择仅用于功率相关的电压换算，不改变电池健康度。"
        )
    elif cell_choice == 2 and voltage_v is not None and voltage_v > 5.6:
        notes.append(
            "已选择串联双电芯，但端电压已高于 5.6 V，系统上报的应是整包电压，功率未再乘 2。"
            "该选择仅用于功率相关的电压换算，不改变电池健康度。"
        )
    counter_ua = _counter_uah(raw, props, sysfs, level_pct, sources)
    charge_full_mah, capacity_source, full_src, fcc_origin = _capacity(raw, props, sysfs)
    design_mah, design_origin = _first_valid(mah_from, (
        *_nodes(sysfs, "charge_full_design", "design_capacity"), *_services(raw, props, "full charge design")))

    # batterystats 统计容量与学习值
    cap_text = (record.get("batterystats") or {}).get("capacity_text", "") or ""
    stats_capacity: float | None = None
    learned_capacity: float | None = None
    found = _STATS_EST_RE.search(cap_text)
    if found:
        stats_capacity = mah_from(found.group(1))
    found = _STATS_LRN_RE.search(cap_text)
    if found:
        learned_capacity = mah_from(found.group(1))

    # 容量基准只来自用户手动填写（按机型保存）。本版本不内置机型容量数据库，
    # 也不再用设备自报的设计值回填额定/典型容量（部分 ROM 直接等于典型容量，不可信）。
    rated_override = _positive_finite(design_override)
    if rated_override is not None and not 100 <= rated_override <= 100000:
        rated_override = None
    rated_mah: float | None = None
    rated_source = ""
    if rated_override is not None:
        rated_mah = rated_override
        rated_source = "本机设置"

    typ_override = _positive_finite(typical_override)
    if typ_override is not None and not 100 <= typ_override <= 100000:
        typ_override = None
    typical_mah: float | None = None
    typical_source = ""
    if typ_override is not None:
        typical_mah = typ_override
        typical_source = "本机设置"
    elif stats_capacity:
        typical_mah = stats_capacity
        typical_source = "系统统计"

    if design_mah:
        for label, value, source in (
            ("额定", rated_mah, rated_source),
            ("典型", typical_mah, typical_source),
        ):
            if value and source == "本机设置" and abs(value - design_mah) / design_mah > 0.5:
                notes.append(
                    f"手动填写的{label}容量 {value:.0f} mAh 与设备自报设计容量 "
                    f"{design_mah:.0f} mAh 相差超过 50%，可能填错机型或容量口径，请核对。"
                )

    system_soh, system_soh_source = _direct_soh(raw, props, sysfs)
    if system_soh is None and record.get("soh_probe"):
        probe = record["soh_probe"]
        system_soh = _soh_from_value(probe.get("value"))
        system_soh_source = probe.get("source", "") or ""

    if system_soh is not None:
        notes.append(
            f"厂商口径 SOH 为 {system_soh:.1f}%（来源：{system_soh_source}），仅作参考。"
            "该值由厂商算法给出，通常偏高，与按 FCC 计算的结果可能差异显著，判断容量衰减应以实测口径为准。"
        )

    # Ultra 修复：统一提前解析 4 级循环次数，使 design_echo 与双电芯判定均可感知 sysfs cycle_count
    cycles, cycles_source = _resolve_cycles(raw, sysfs, record)

    # 驱动回填设计值判定
    echo_tol = max(5.0, design_mah * 0.001) if design_mah else 0.0
    design_echo = bool(
        charge_full_mah
        and design_mah
        and abs(charge_full_mah - design_mah) <= echo_tol
        and cycles != 0
    )
    if design_echo:
        cyc_label = cycles if cycles is not None else "未知"
        notes.append(
            f"内核上报的满充容量（{charge_full_mah:.0f} mAh）与设计容量完全相同"
            f"（循环 {cyc_label} 次），判定为驱动回填设计值，该读数不可用。"
        )
        charge_full_mah = None
        capacity_source = "design_echo"

    # 未收敛电量计判定
    unlearned = False
    predicted_fcc: float | None = None
    if not is_full and charge_full_mah and counter_ua and level_pct and level_pct >= 20:
        implied = (counter_ua / 1000.0) / (level_pct / 100.0)
        if charge_full_mah < implied * 0.7:
            notes.append(
                f"内核报告的满充容量（{charge_full_mah:.0f} mAh）比按当前电量推算的{implied:.0f} mAh 显著偏低，"
                "说明电量计本轮学习尚未收敛。下方 SOH 是按该读数估算的未满充预测值，误差可能较大；准确值请充至 100% 后复测。"
            )
            predicted_fcc = charge_full_mah
            charge_full_mah = None
            capacity_source = "unlearned"
            unlearned = True

    # 电量计学习值回退
    learned_trusted = bool(
        learned_capacity
        and stats_capacity
        and abs(learned_capacity - stats_capacity) > max(50.0, stats_capacity * 0.03)
    )
    if charge_full_mah is None and learned_trusted and not unlearned:
        charge_full_mah = learned_capacity
        capacity_source = "learned"
        notes.append(
            f"FCC 取自电量计学习值 {learned_capacity:.0f} mAh。内核节点不可读时，该值比按 SOC 反推更可靠；"
            "反推在未满充时偏低：SOC 已显示 100%，库仑计积分仍在累积。"
        )

    # 库仑计反推回退
    if charge_full_mah is None and counter_ua and level_pct and level_pct >= 10 and not unlearned:
        estimated = round((counter_ua / 1000.0) / (level_pct / 100.0), 1)
        if not 100 <= estimated <= 100000:
            notes.append("按电量反推的容量超出合理范围，已忽略。")
        elif typical_mah and not (typical_mah * 0.4 <= estimated <= typical_mah * 2.0):
            ref_name = typical_source or "系统统计"
            notes.append(
                f"按剩余电量反推出的满充容量（{estimated:.1f} mAh）与{ref_name}值（{typical_mah:.0f} mAh）"
                "偏差超限，已剔除该估算，避免输出错误 SOH。"
            )
        else:
            charge_full_mah = estimated
            capacity_source = "estimated"
            if design_echo:
                notes.append("内核回填的 FCC 不可用，改用「剩余电量 ÷ SOC」反推。")
            elif is_full:
                notes.append(
                    "内核节点不可读，FCC 按「剩余电量 ÷ SOC」反推。当前 SOC 接近满电读数，积分仍可能随加充变化，反推值存在误差。"
                )
            else:
                notes.append("内核节点不可读，FCC 按「剩余电量 ÷ SOC」反推。满充后加充并静置可减少误差。")

    # 框架统计值兜底（不参与 SOH）
    if charge_full_mah is None and stats_capacity and not unlearned:
        charge_full_mah = stats_capacity
        capacity_source = "stats"
        notes.append("FCC 仅取自框架统计值（设计容量），只可参考，不能用于判定 SOH。请充满后重新采集。")

    # 可信基准判定
    basis_rated_ok = rated_source in _TRUSTED_BASIS
    basis_typical_ok = typical_source in _TRUSTED_BASIS
    capacity_basis_missing = not (basis_rated_ok or basis_typical_ok)

    # 双电芯单芯上报 ×2 折算（保留原版全部阈值与启发式）
    dual_cell_scaled = False
    model_code = (dev_in.get("model") or record.get("model") or "").strip()
    brand_name = (dev_in.get("brand") or "").strip().lower()
    basis_for_cells: float | None = None
    if rated_mah and basis_rated_ok:
        basis_for_cells = rated_mah
    elif typical_mah and basis_typical_ok:
        basis_for_cells = typical_mah

    cell_ratio = (charge_full_mah / basis_for_cells) if (charge_full_mah and basis_for_cells) else None
    DUAL_MAX_RATIO = 0.525
    is_vivo_family = (brand_name in ("iqoo", "vivo")) or model_code.upper().startswith("V")

    if (
        charge_full_mah
        and model_code in DUAL_CELL_MODELS
        and cell_ratio is not None
        and 0.35 <= cell_ratio <= DUAL_MAX_RATIO
    ):
        single_cell = charge_full_mah
        charge_full_mah = round(single_cell * 2, 1)
        dual_cell_scaled = True
        notes.append(
            f"该机型为双电芯，内核仅上报单芯容量（{single_cell:.0f} mAh），"
            f"已按 ×2 折算为整包 {charge_full_mah:.0f} mAh 后计算 SOH。"
        )

    if (
        not dual_cell_scaled
        and charge_full_mah
        and cell_ratio is not None
        and 0.3 <= cell_ratio <= DUAL_MAX_RATIO
        and cycles is not None
        and 0 < cycles <= 600
        and is_vivo_family
    ):
        single_cell = charge_full_mah
        charge_full_mah = round(single_cell * 2, 1)
        dual_cell_scaled = True
        notes.append(
            f"循环 {cycles} 次，实测却只有基准的 {cell_ratio * 100:.0f}%，明显不符合正常衰减规律；"
            f"疑似双电芯机型仅上报单芯容量，已按 ×2 折算为 {charge_full_mah:.0f} mAh。"
            "机型的电芯配置尚未核实，折算结果仅供参考，不参与评级。"
        )

    if (
        not dual_cell_scaled
        and charge_full_mah
        and cell_ratio is not None
        and DUAL_MAX_RATIO < cell_ratio <= 0.65
        and (model_code in DUAL_CELL_MODELS or is_vivo_family)
    ):
        notes.append(
            f"实测约为基准的 {cell_ratio * 100:.0f}%，若按双电芯 ×2 折算会超过 100%，"
            "不符合单芯上报的特征，因此按真实读数处理。"
        )

    # SOH 双口径计算
    health_pct: float | None = None
    health_typical: float | None = None
    health_source = ""
    if charge_full_mah:
        health_source = _HEALTH_SOURCE_MAP.get(capacity_source, "估算")
        if rated_mah and basis_rated_ok:
            health_pct = round(charge_full_mah / rated_mah * 100, 1)
        if typical_mah and basis_typical_ok:
            health_typical = round(charge_full_mah / typical_mah * 100, 1)
        if capacity_basis_missing:
            notes.append(
                "未找到可信的容量基准：本版本不内置机型库，也尚未手动填写该机型的容量。"
                "设备自报的设计容量与电量计学习值同源，相除会接近 100%，因此本次不计算 SOH。"
                "请按官网规格填写典型容量（额定容量选填）后重测。"
            )

    if capacity_source == "stats":
        health_pct = None
        health_typical = None
        health_source = ""

    # 未满充预测 SOH（Ultra：同样遵循 TRUSTED_BASIS，避免拿不可信自报设计容量计算）
    health_pct_pred: float | None = None
    health_typical_pred: float | None = None
    if charge_full_mah is None and predicted_fcc:
        if rated_mah and basis_rated_ok:
            health_pct_pred = round(predicted_fcc / rated_mah * 100, 1)
        if typical_mah and basis_typical_ok:
            health_typical_pred = round(predicted_fcc / typical_mah * 100, 1)

    health_grade_allowed = bool(
        test_conditions_confirmed
        and capacity_source != "stats"
        and not (dual_cell_scaled and model_code not in DUAL_CELL_MODELS)
        and (health_pct is not None or health_typical is not None)
    )

    base_health = health_typical if health_typical is not None else health_pct
    if base_health is not None:
        if base_health > 105:
            health_grade_allowed = False
            notes.append(
                f"SOH 为 {base_health:.0f}%，超过 105%，暂停评级。通常为容量基准与机型不符，"
                "例如容量基准填错机型、双电芯仅上报单芯或已合计，也可能读数未校准。可用 --design / --typical 指定正确容量后复测。"
            )
        elif base_health > 100:
            basis_word = "典型容量" if health_typical is not None else "额定容量"
            notes.append(
                f"SOH 超过 100%，表示 FCC 高于{basis_word}。更换过电池、新电芯前若干次循环、"
                "容量标定偏保守，或未满充时反推偏高，都可能出现该结果，不构成异常。建议满充后复测确认。"
            )
        elif base_health < 60:
            notes.append(
                "SOH 低于 60%。除容量衰减外，也可能是双电芯机型仅上报单芯容量，或电量计尚未收敛。应结合续航表现综合判断。"
            )

        if rated_mah and rated_mah < 3000:
            notes.append(
                "额定容量低于 3000 mAh，该机型可能为双电芯且仅上报单芯，SOH 将失真。请对照厂商公布的额定容量核对。"
            )

        if not is_full and counter_ua and charge_full_mah and (counter_ua / 1000.0) > charge_full_mah * 1.02:
            notes.append("当前剩余电量高于 FCC 读数，说明 FCC 尚未完成学习。充满后重新采集方可采信。")

    if system_soh is not None and base_health is not None and (system_soh - base_health) > 5:
        notes.append(
            f"厂商上报健康度 {system_soh:.1f}%，明显高于按满充容量算出的 {base_health:.1f}%。"
            "两者口径不同：厂商值通常含补偿，且可能未扣除容量锁定，不可直接等同。观察衰减应固定同一口径纵向比较。"
        )

    compare_learned = (learned_capacity * 2) if (learned_capacity and dual_cell_scaled) else learned_capacity
    if (
        compare_learned
        and charge_full_mah
        and capacity_source in ("estimated", "sysfs", "oplus")
        and abs(compare_learned - charge_full_mah) > compare_learned * 0.1
    ):
        src_phrase = "按电量反推的" if capacity_source == "estimated" else f"当前采用（{health_source or '实测'}）的"
        notes.append(
            f"系统给出的满充容量（{compare_learned:.0f} mAh）与{src_phrase} {charge_full_mah:.0f} mAh "
            f"相差超过 10%。口径不同，此处采用{'反推值' if capacity_source == 'estimated' else '实测值'}，SOH 仅作参考。"
        )

    # 循环次数诊断说明
    if cycles is None:
        notes.append("这台设备没有提供循环次数：内核节点不可读，广播中亦无该字段。可用 --cycles 手动录入。")
    elif cycles > 3000:
        notes.append(
            f"循环次数 {cycles} 次，超出常见范围（多数设备在 1000~2000 次）。部分 ROM 会将该值放大 100 倍，请核对后采用。"
        )

    # 低循环锁容特征提示
    baseline = design_mah or rated_mah
    if cycles is not None and 0 < cycles < 50 and baseline and charge_full_mah:
        if charge_full_mah / baseline < 0.95:
            ratio = charge_full_mah / baseline * 100.0
            notes.append(
                f"FCC 仅为设计容量的 {ratio:.0f}%，而循环次数只有 {cycles} 次。"
                "这更符合容量锁定（锁容）特征：系统仅开放部分电芯容量，或电量计学习尚未收敛。"
                "未必是容量衰减。真实可用容量需通过售后恒流放电实测确认。"
            )

    if not is_full and not near_full_charging and charge_full_mah and capacity_source in ("sysfs", "oplus", "learned", "estimated"):
        notes.append("当前未满充。FCC 由电量计在满充时更新，该值仅作参考，不参与评级。请按建议的加充与息屏静置条件重测。")

    if no_current:
        statuses = record.get("sysfs_status") or {}
        if any(v in ("denied", "partial") for v in statuses.values()):
            notes.append("系统未向 ADB 开放瞬时电流：内核电池节点权限受限，系统服务也未提供电流字段。功率无法直接计算；实时监控会尝试按电量计变化给出标注为估算的平均值。")
        else:
            notes.append("系统未提供有效的电流读数，功率无法计算。可能与设备支持范围或读取权限有关。")
    elif "毫安推定" in sources["current_a"]:
        notes.append("该接口未标电流单位，按毫安推定。电池端功率为估算值。")

    if current_a is not None and status_code == 2 and current_a < 0:
        notes.append("电流符号与充电状态不一致。部分厂商的电流方向定义相反，功率按绝对值显示。")

    if temp_c is not None and temp_c >= 40:
        notes.append("电池温度偏高。充电时建议取下保护壳，避免高负载同时充电。")

    counter_mah = round(counter_ua / 1000.0, 1) if counter_ua else None
    if counter_mah and charge_full_mah and level_pct:
        expected = charge_full_mah * level_pct / 100.0
        if abs(counter_mah - expected) > charge_full_mah * 0.08:
            counter_mah = None

    sources.update({
        "charge_full_mah": {"learned": "电量计学习值", "estimated": "剩余电量 ÷ SOC",
                            "stats": "框架设计容量", "design_echo": "设计值回填"}.get(capacity_source, fcc_origin),
        "system_soh": system_soh_source, "cycles": cycles_source, "design_mah": design_origin,
        "rated_mah": rated_source, "typical_mah": typical_source,
    })
    return {
        "simulated": simulated,
        "sysfs_status": dict(record.get("sysfs_status") or {}),
        "sources": sources,
        "device": dict(dev_in),
        "collected_at": record.get("collected_at"),
        "level_pct": level_pct,
        "status_code": status_code,
        "status_text": STATUS_TEXT.get(status_code, "—") if status_code else "—",
        "health_code": health_code,
        "health_text": HEALTH_TEXT.get(health_code, "—") if health_code else "—",
        "temp_c": temp_c,
        "voltage_v": voltage_v,
        "power_voltage_v": power_voltage_v,
        "series_cells": series_cells,
        "current_a": current_a,
        "power_w": power_w,
        "current_estimated": False,
        "charge_counter_mah": counter_mah,
        "charge_full_mah": charge_full_mah,
        "rated_mah": rated_mah,
        "rated_source": rated_source,
        "typical_mah": typical_mah,
        "typical_source": typical_source,
        "design_mah": rated_mah or typical_mah,
        "capacity_source": capacity_source,
        "capacity_node": full_src or "",
        "health_pct": health_pct,
        "health_typical": health_typical,
        "predicted_fcc": predicted_fcc,
        "health_pct_pred": health_pct_pred,
        "health_typical_pred": health_typical_pred,
        "is_full": is_full,
        "test_conditions_confirmed": test_conditions_confirmed,
        "health_grade_allowed": health_grade_allowed,
        "system_soh": system_soh,
        "system_soh_source": system_soh_source,
        "capacity_basis_missing": capacity_basis_missing,
        "health_source": health_source,
        "cycles": cycles,
        "cycles_source": cycles_source,
        "notes": notes,
        "errors": list(record.get("errors") or []),
        "sysfs_nodes": sorted(sysfs),
    }


def health_level(pct: float) -> tuple[str, str]:
    if pct >= 90:
        return ("优秀", "green")
    if pct >= 80:
        return ("良好", "green")
    return ("建议更换", "red")


# ────────────────────────────── 配置、快照与历史 CSV 持久化（原子 & 线程安全） ──────────────────────────────


def _slug_filename(text: str, fallback: str = "unknown") -> str:
    """把任意字符串变成安全的文件名片段（防御路径穿越、非法字符与 Windows 保留设备名）。"""
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    cleaned = _SLUG_RE.sub("_", normalized)
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    cleaned = cleaned.strip("._- ")
    if not cleaned:
        cleaned = fallback
    stem_upper = cleaned.split(".", 1)[0].upper()
    if stem_upper in _WIN_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned[:60]


def save_snapshot(record: dict) -> Path:
    """把一次采集的原始数据原子存成快照（同秒多次采集自动去重不覆盖）。"""
    with _SNAP_LOCK:
        SNAP_DIR.mkdir(parents=True, exist_ok=True)
        model = (record.get("device") or {}).get("model", "") or "unknown"
        stamp = (
            str(record.get("collected_at") or "unknown")
            .replace("-", "")
            .replace(":", "")
            .replace("T", "_")
        )
        safe_model = _slug_filename(model)
        safe_stamp = _slug_filename(stamp)
        snap_root = SNAP_DIR.resolve()

        path = SNAP_DIR / f"{safe_model}_{safe_stamp}.json"
        if path.resolve().parent != snap_root:
            safe_model = "unknown"
            path = SNAP_DIR / f"unknown_{safe_stamp}.json"

        # 防止同秒多次采集互相静默覆盖
        if path.exists():
            for idx in range(1, 1000):
                cand = SNAP_DIR / f"{safe_model}_{safe_stamp}_{idx}.json"
                if not cand.exists():
                    path = cand
                    break

        payload = json.dumps(_sanitize_json_obj(record), ensure_ascii=False, indent=2, allow_nan=False)
        _write_text_atomic(path, payload, encoding="utf-8")
        return path


def load_config() -> dict:
    with _CONFIG_LOCK:
        if not CONFIG_JSON.is_file():
            return {}
        try:
            data = json.loads(CONFIG_JSON.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}


def save_config(config: dict) -> None:
    with _CONFIG_LOCK:
        safe_cfg = config if isinstance(config, dict) else {}
        payload = json.dumps(_sanitize_json_obj(safe_cfg), ensure_ascii=False, indent=2, allow_nan=False)
        _write_text_atomic(CONFIG_JSON, payload, encoding="utf-8")


def normalize_cells(value) -> int:
    """电芯选择：1=单电芯，2=串联双电芯，其余/未填返回 0。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number in (1, 2) else 0


def device_config(config: dict, model: str) -> dict:
    """按型号取配置。不同手机各自存一份，换机后不会串用旧容量。"""
    if not model or not isinstance(config, dict):
        return {}
    devices = config.get("devices")
    if not isinstance(devices, dict):
        return {}
    entry = devices.get(model)
    return entry if isinstance(entry, dict) else {}


def update_device_config(config: dict, model: str, **values) -> None:
    if not model or not isinstance(config, dict):
        return
    devices = config.get("devices")
    if not isinstance(devices, dict):
        devices = {}
        config["devices"] = devices
    entry = devices.get(model)
    if not isinstance(entry, dict):
        entry = {}
        devices[model] = entry
    entry.update(values)


def migrate_legacy_config(config: dict, model: str) -> bool:
    """旧版把容量直接写在顶层、没有绑定设备，这里迁移到当前设备名下。"""
    if not isinstance(config, dict) or "devices" in config or not model:
        return False
    legacy = {k: config.pop(k) for k in ("design_mah", "cycles") if k in config}
    if not legacy:
        return False
    config["devices"] = {model: legacy}
    return True


class HistoryError(Exception):
    """历史文件读写失败时抛出，便于 CLI 给出可读提示而不是 traceback。"""


def _read_history_text() -> tuple[str, str]:
    try:
        raw = HISTORY_CSV.read_bytes()
    except OSError as exc:
        raise HistoryError(f"读取 history.csv 失败：{exc}") from exc
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise HistoryError(
        "无法识别 history.csv 的编码（已尝试 UTF-8 与 GB18030）。请先备份文件，再用 UTF-8 保存后重试。"
    )


def _parse_history() -> tuple[list[str], list[list[str]], str]:
    if not HISTORY_CSV.is_file():
        return [], [], "utf-8-sig"
    text, encoding = _read_history_text()
    try:
        rows = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as exc:
        raise HistoryError(f"history.csv 格式无法解析：{exc}") from exc
    if not rows:
        return [], [], encoding
    return rows[0], rows[1:], encoding


def _validate_history_header(header: list[str]) -> None:
    """只允许当前表头，或当前表头的严格前缀（旧版追加字段）。"""
    if not header:
        return
    if header == CSV_FIELDS or header == CSV_FIELDS[: len(header)]:
        return
    hdr_set = frozenset(header)
    extra = [name for name in header if name not in _CSV_FIELDS_SET]
    missing = [name for name in CSV_FIELDS if name not in hdr_set]
    raise HistoryError(
        f"history.csv 表头与当前字段不一致：多出 {extra or '无'}，缺少 {missing or '无'}。"
        "为避免静默丢列，已停止自动迁移；请先备份文件，必要时手动整理表头。"
    )


def _normalize_row(values: list) -> list:
    n = len(values)
    if n == _CSV_FIELD_COUNT:
        return values
    if n < _CSV_FIELD_COUNT:
        return list(values) + [""] * (_CSV_FIELD_COUNT - n)
    return list(values[:_CSV_FIELD_COUNT])


def _write_history_atomic(header: list[str], rows: list[list]) -> None:
    """先写唯一临时文件并 fsync，再原子替换（带 Windows 瞬态占用退避重试）。"""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HistoryError(f"无法创建数据目录 {DATA_DIR}：{exc}") from exc

    tmp = _unique_tmp_path(HISTORY_CSV)
    try:
        with open(tmp, "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(header)
            writer.writerows(rows)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        _replace_with_retry(tmp, HISTORY_CSV)
    except PermissionError as exc:
        raise HistoryError(
            "history.csv 被占用（可能正在 Excel/WPS 中打开），请关闭后重试。"
        ) from exc
    except OSError as exc:
        raise HistoryError(f"写入 history.csv 失败：{exc}") from exc
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _ensure_and_load_history(write_if_migrated: bool = True) -> tuple[list[str], list[list[str]], str]:
    """单次读取、校验并在需要时迁移 history.csv，消除 save_history() 双重全量读写解析。"""
    header, rows, encoding = _parse_history()
    if not header:
        return [], [], encoding
    _validate_history_header(header)
    if header == CSV_FIELDS and encoding == "utf-8-sig":
        return header, rows, encoding

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = HISTORY_CSV.with_name(f"{HISTORY_CSV.stem}.{stamp}.bak{HISTORY_CSV.suffix}")
    try:
        shutil.copy2(HISTORY_CSV, backup)
    except OSError as exc:
        raise HistoryError(f"备份 history.csv 失败，已取消迁移：{exc}") from exc

    normalized = [_normalize_row(r) for r in rows]
    if write_if_migrated:
        _write_history_atomic(CSV_FIELDS, normalized)
    return list(CSV_FIELDS), normalized, "utf-8-sig"


def _ensure_csv_schema() -> None:
    """把历史文件规范到当前表头与 UTF-8 编码。"""
    with _HISTORY_LOCK:
        _ensure_and_load_history(write_if_migrated=True)


def _history_devices_path() -> Path:
    """Sidecar file storing per-row physical device identity without changing the 20-col CSV."""
    return HISTORY_CSV.with_name(f"{HISTORY_CSV.stem}_devices.json")


def device_identity(model, serial) -> dict | None:
    """Stable, privacy-preserving identity for one physical handset (model + ADB serial)."""
    model = str(model or "").strip()
    serial = str(serial or "").strip()
    if not model or not serial:
        return None
    digest = hashlib.sha256(f"{model}\x1f{serial}".encode("utf-8", "replace")).hexdigest()[:16]
    tail = serial[-6:] if len(serial) > 6 else serial
    return {"id": digest, "tail": tail, "model": model}


def _history_row_fingerprint(values) -> str:
    canonical = "\x1f".join("" if v is None else str(v) for v in values)
    return hashlib.sha256(canonical.encode("utf-8", "replace")).hexdigest()[:24]


def _read_history_device_map() -> dict[str, list[dict]]:
    path = _history_devices_path()
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return {}
    rows = payload.get("rows") if isinstance(payload, dict) else None
    if not isinstance(rows, dict):
        return {}
    clean: dict[str, list[dict]] = {}
    for fp, entries in rows.items():
        if not isinstance(fp, str) or not isinstance(entries, list):
            continue
        good = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            ident = str(entry.get("id") or "")[:32]
            if not ident:
                continue
            good.append({
                "id": ident,
                "tail": str(entry.get("tail") or "")[:12],
                "model": str(entry.get("model") or "")[:80],
            })
        if good:
            clean[fp] = good
    return clean


def _remember_history_device(row_values: list, dev: dict) -> None:
    """Attach device identity after the history row is saved; sidecar failure never loses history."""
    ident = device_identity(dev.get("model"), dev.get("history_serial") or dev.get("serial"))
    if not ident:
        return
    path = _history_devices_path()
    mapping = _read_history_device_map()
    fp = _history_row_fingerprint(row_values)
    mapping.setdefault(fp, []).append(ident)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "rows": mapping}
        _write_text_atomic(path, json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    except OSError:
        # Keep the saved 20-col history usable even if the sidecar cannot be written.
        pass


def save_history(report: dict) -> Path:
    if report.get("simulated") or report.get("demo"):
        raise HistoryError("模拟数据不能写入真实历史。")
    with _HISTORY_LOCK:
        # Ultra 优化：单次读取/校验（需要迁移时仅备份，并在末尾连同新行一次原子落盘！）
        _, rows, _ = _ensure_and_load_history(write_if_migrated=False)
        dev = report.get("device") or {}
        raw_values = [
            report.get("collected_at", ""),
            dev.get("brand", ""),
            dev.get("model", ""),
            dev.get("android", ""),
            dev.get("sdk", ""),
            report.get("level_pct", ""),
            report.get("status_text", ""),
            report.get("temp_c", ""),
            report.get("voltage_v", ""),
            report.get("current_a", ""),
            report.get("power_w", ""),
            report.get("charge_full_mah", ""),
            report.get("design_mah", ""),
            report.get("capacity_source", ""),
            report.get("health_pct", ""),
            report.get("cycles", ""),
            report.get("cycles_source", ""),
            report.get("rated_mah", ""),
            report.get("typical_mah", ""),
            report.get("health_typical", ""),
        ]
        new_row = ["" if v is None else v for v in raw_values]
        normalized = [_normalize_row(r) for r in rows]
        normalized.append(new_row)
        _write_history_atomic(CSV_FIELDS, normalized)
        _remember_history_device(new_row, dev)
        return HISTORY_CSV


def load_history(model_filter: str | None = None) -> list[dict]:
    with _HISTORY_LOCK:
        header, rows, _ = _parse_history()
        if not header:
            return []
        _validate_history_header(header)
        hdr_len = len(header)
        model_idx = header.index("model") if (model_filter and "model" in header) else -1
        mapping = _read_history_device_map()
        seen: dict[str, int] = {}
        records: list[dict] = []
        for values in rows:
            if not values or not any(v.strip() for v in values):
                continue
            if model_idx >= 0:
                mv = values[model_idx] if model_idx < len(values) else ""
                if mv != model_filter:
                    continue
            if len(values) == hdr_len:
                row = dict(zip(header, values))
            else:
                row = {name: (values[i] if i < len(values) else "") for i, name in enumerate(header)}
            canon = [row.get(field, "") for field in CSV_FIELDS]
            fp = _history_row_fingerprint(canon)
            occurrence = seen.get(fp, 0)
            seen[fp] = occurrence + 1
            entries = mapping.get(fp) or []
            ident = entries[occurrence] if occurrence < len(entries) else None
            row["_device_id"] = ident["id"] if ident else ""
            row["_serial_tail"] = ident["tail"] if ident else ""
            records.append(row)
        records.sort(key=lambda r: r.get("collected_at", ""))
        return records


# ────────────────────────────── CLI 展示与入口（保持 100% 接口兼容） ──────────────────────────────


def bar(pct: float, width: int = 16, ascii_mode: bool = False) -> str:
    clamped = max(0.0, min(100.0, float(pct)))
    full = int(round(clamped / 100.0 * width))
    ch_on, ch_off = ("#", "-") if ascii_mode else ("█", "░")
    return ch_on * full + ch_off * (width - full)


def wrap_bullet(text: str, width: int = 56) -> list[str]:
    """按显示宽度折行：首行带圆点，续行与正文对齐。"""
    lines: list[str] = []
    cur = ""
    cur_w = 0
    for ch in str(text):
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if cur and cur_w + cw > width:
            lines.append(cur)
            cur = ch
            cur_w = cw
        else:
            cur += ch
            cur_w += cw
    if cur:
        lines.append(cur)
    if not lines:
        return ["· "]
    return [f"· {lines[0]}"] + [f"  {ln}" for ln in lines[1:]]


def level_line(pal: Palette, label: str, value: str, extra: str = "", tone: str = "") -> str:
    val_s = getattr(pal, tone)(value) if (tone and hasattr(pal, tone)) else value
    tail = f"  {pal.dim(extra)}" if extra else ""
    return f"  {pad(label, 14)}{val_s}{tail}"


def render(report: dict, pal: Palette, ascii_mode: bool = False) -> str:
    dev = report.get("device") or {}
    model = dev.get("model", "") or "未知设备"
    title = dev.get("market") or model
    lines = [
        pal.bold(f"\n  {title} ({model})  ·  Android {dev.get('android', '?')} (API {dev.get('sdk', '?')})"),
        pal.dim(f"  采集时间：{str(report.get('collected_at', '')).replace('T', ' ')}"),
        "",
    ]
    base = report.get("health_typical") if report.get("health_typical") is not None else report.get("health_pct")
    if base is not None:
        verdict, tone = health_level(base) if report.get("health_grade_allowed") else ("参考", "yellow")
        lines.append(level_line(pal, "健康度 SOH", f"{base:.1f}%  {bar(base, 16, ascii_mode)}  {verdict}", tone=tone))
    if report.get("charge_full_mah"):
        lines.append(level_line(pal, "满充容量 FCC", f"{report['charge_full_mah']:.0f} mAh", report.get("capacity_source", "")))
    if report.get("level_pct") is not None:
        lines.append(level_line(pal, "荷电状态 SOC", f"{report['level_pct']:.0f}%", report.get("status_text", "")))
    if report.get("temp_c") is not None:
        lines.append(level_line(pal, "电池温度", f"{report['temp_c']:.1f} °C"))
    if report.get("voltage_v") is not None:
        lines.append(level_line(pal, "端电压", f"{report['voltage_v']:.3f} V"))
    if report.get("current_a") is not None:
        lines.append(level_line(pal, "电流 / 功率", format_current_a(report["current_a"]), format_power_w(report.get("power_w"))))
    if report.get("cycles") is not None:
        lines.append(level_line(pal, "循环次数", f"{report['cycles']} 次", report.get("cycles_source", "")))
    if not report.get("test_conditions_confirmed") and not report.get("simulated"):
        lines.append("  " + RETEST_GUIDANCE)
    if report.get("notes"):
        lines.append("")
        for note in report["notes"]:
            for wl in wrap_bullet(note, 64):
                lines.append("  " + pal.dim(wl))
    return "\n".join(lines) + "\n"


def render_history(rows: list[dict], pal: Palette, ascii_mode: bool = False) -> str:
    if not rows:
        return pal.dim("  暂无历史记录。\n")
    out = [pal.bold(f"\n  历史记录（共 {len(rows)} 条）\n")]
    for r in rows[-20:]:
        ts = str(r.get("collected_at", "")).replace("T", " ")[:16]
        mdl = r.get("model", "")
        fcc = r.get("charge_full_mah", "")
        soh = r.get("health_typical") or r.get("health_pct") or "—"
        cyc = r.get("cycles") or "—"
        out.append(f"  {ts}  {pad(mdl, 12)}  FCC={pad(fcc, 7)}  SOH={pad(soh, 6)}  循环={cyc}")
    return "\n".join(out) + "\n"


def diagnose(record: dict, report: dict, pal: Palette) -> str:
    """数据源自检：只报告每个源给出了什么、彼此是否矛盾，不评判电池好坏。"""
    dev = record.get("device") or {}
    sysfs_st = record.get("sysfs_status") or {}
    lines = [
        pal.bold(f"\n  数据源自检 · {dev.get('model', '未知机型')}"),
        f"  battery_raw 字段数：{len(record.get('battery_raw') or {})}",
        f"  properties_raw 字段数：{len(record.get('properties_raw') or {})}",
        f"  power_supply 状态：{sysfs_st or '无'}",
        f"  capacity_source：{report.get('capacity_source')}  FCC：{report.get('charge_full_mah')}",
        f"  cycles：{report.get('cycles')} ({report.get('cycles_source') or '无'})",
        f"  system_soh：{report.get('system_soh')} ({report.get('system_soh_source') or '无'})",
    ]
    return "\n".join(lines) + "\n"


def ask_rated(report: dict, pal: Palette) -> float | None:
    """运行时补录额定容量。输入合法数字返回该值，跳过返回 None。"""
    try:
        raw = input(pal.cyan("  请输入额定容量 mAh（直接回车跳过）：")).strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if not raw:
        return None
    return _positive_finite(raw)


def fail(message: str, hint: str = "") -> int:
    print(f"错误：{message}", file=sys.stderr)
    if hint:
        print(hint, file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Android 电池状态采集与健康跟踪（Ultra）")
    parser.add_argument("--history", action="store_true", help="查看历史记录")
    parser.add_argument("--confirm-charge", action="store_true",
                        help="确认已在到达 100%% 后加充 20–40 分钟，连接后息屏静置 2 分钟")
    parser.add_argument("--raw", action="store_true", help="显示原始采集数据")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    parser.add_argument("--diagnose", action="store_true", help="输出数据源自检")
    parser.add_argument("--no-save", action="store_true", help="只采集，不写入历史")
    parser.add_argument("--snapshot", action="store_true", help="保存原始快照 JSON")
    parser.add_argument("--serial", default=None, help="指定设备序列号")
    parser.add_argument("--design", type=float, default=None, help="覆盖额定容量 (mAh)")
    parser.add_argument("--typical", type=float, default=None, help="覆盖典型容量 (mAh)")
    parser.add_argument("--cells", type=int, choices=(1, 2), default=None,
                        help="电芯类型：1 单电芯，2 串联双电芯（仅影响功率换算，不影响健康度）")
    parser.add_argument("--cycles", type=int, default=None, help="手动录入循环次数")
    args = parser.parse_args(argv)

    pal = Palette(sys.stdout.isatty() and _enable_ansi_on_windows())
    if any(x is not None and not (100 <= x <= 100000) for x in (args.design, args.typical)):
        return fail("容量必须在 100 至 100000 mAh 之间。")
    if args.design and args.typical and args.design > args.typical:
        return fail("额定容量不能大于典型容量。")
    if args.cycles is not None and not 0 <= args.cycles <= 1_000_000:
        return fail("循环次数超出有效范围。")
    if args.history:
        try:
            print(render_history(load_history(), pal, ascii_only()))
            return 0
        except (HistoryError, OSError) as exc:
            return fail(str(exc))

    adb_exe = find_adb()
    if not adb_exe:
        return fail("未找到 adb", ADB_HINT)

    devices, error = scan_devices(adb_exe)
    if error:
        return fail(error)
    usable = [d for d in devices if d.get("state") == "device"]
    if not usable:
        return fail("未检测到已授权的 Android 设备。")
    if args.serial and args.serial not in {d["serial"] for d in usable}:
        return fail("指定设备不在线或未授权。")
    if len(usable) > 1 and not args.serial:
        return fail("检测到多台设备，请用 --serial 指定目标。")
    serial = args.serial or usable[0]["serial"]

    adb = Adb(adb_exe, serial)
    try:
        record = collect(adb)
        if args.snapshot:
            save_snapshot(record)
    except (RuntimeError, OSError) as exc:
        return fail(str(exc))

    cfg = load_config()
    model = (record.get("device") or {}).get("model", "")
    entry = device_config(cfg, model)
    rated = args.design if args.design is not None else entry.get("rated")
    typical = args.typical if args.typical is not None else entry.get("typical")
    if args.cycles is not None and args.cycles >= 0:
        record["manual_cycles"] = args.cycles
    rep = derive(record, rated, typical, test_conditions_confirmed=args.confirm_charge,
                 cells=args.cells if args.cells is not None else (entry.get("cells") or 1))
    if not args.no_save and not rep["simulated"]:
        try:
            save_history(rep)
        except (HistoryError, OSError) as exc:
            print(f"警告：{exc}", file=sys.stderr)

    if args.raw:
        print(json.dumps(_sanitize_json_obj(record), ensure_ascii=False, indent=2, allow_nan=False))
    elif args.json:
        print(json.dumps(_sanitize_json_obj(rep), ensure_ascii=False, indent=2, allow_nan=False))
    elif args.diagnose:
        print(diagnose(record, rep, pal))
    else:
        print(render(rep, pal, ascii_only()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

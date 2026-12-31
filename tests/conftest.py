# SPDX-License-Identifier: GPL-3.0-only
"""Shared test helpers and FakeAdb Android shell simulator."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class FakeAdb:
    """Deterministic Android ADB simulator supporting both legacy and batched commands."""

    def __init__(
        self,
        serial: str = "FAKE1234",
        *,
        fail_getprop: bool = False,
        has_cycle_broadcast: bool = False,
        has_grep: bool = True,
        has_sysfs_soh: bool = False,
        has_charge_full: bool = True,
        vendor_soh_after_enum: bool = True,
        extra_dirs: int = 4,
    ):
        self.exe = "adb.exe"
        self.serial = serial
        self.fail_getprop = fail_getprop
        self.has_cycle_broadcast = has_cycle_broadcast
        self.has_grep = has_grep
        self.has_sysfs_soh = has_sysfs_soh
        self.has_charge_full = has_charge_full
        self.vendor_soh_after_enum = vendor_soh_after_enum
        self.calls: list[str] = []
        self._lock = threading.Lock()
        self.dirs = ["battery", "bms"] + [
            f"psu_{n}" for n in ("usb", "ac", "dc", "wireless", "pc_port", "main")[:extra_dirs]
        ]
        self.getprop_text = "\n".join(
            [
                "[ro.product.brand]: [OnePlus]",
                "[ro.product.model]: [PJD110]",
                "[ro.product.marketname]: [一加 12]",
                "[ro.product.device]: [OP5929L1]",
                "[ro.build.version.release]: [16]",
                "[ro.build.version.sdk]: [36]",
                "[ro.build.display.id]: [PJD110_16.0.0.100]",
            ]
        )
        self.bat_text = (
            "Current Battery Service state:\n"
            "  AC powered: true\n"
            "  USB powered: false\n"
            "  status: 5\n"
            "  health: 2\n"
            "  present: true\n"
            "  level: 100\n"
            "  scale: 100\n"
            "  voltage: 4352\n"
            "  temperature: 274\n"
            "  charge counter: 4688000\n"
        )
        self.props_text = "current now: -120000\n"
        self.battery_nodes = {
            "capacity": "100",
            "voltage_now": "4352000",
            "current_now": "-120000",
            "temp": "274",
            "status": "Full",
            "health": "Good",
            "charge_counter": "4688000",
            "present": "1",
        }
        if has_charge_full:
            self.battery_nodes["charge_full"] = "4688900"
            self.battery_nodes["charge_full_design"] = "5260000"
        if has_sysfs_soh:
            self.battery_nodes["battery_soh"] = "93"

    def shell(self, cmd: str, timeout: int = 25) -> tuple[int, str, str]:
        with self._lock:
            self.calls.append(cmd)

        # Batched core script (Ultra)
        if "__BS_END_9F4A2C__" in cmd:
            out: list[str] = []
            if "__BS_SEC_9F4A2C__GETPROP" in cmd:
                out.append("__BS_SEC_9F4A2C__GETPROP")
                if self.fail_getprop:
                    out.append("__RC__=1")
                else:
                    out.append(self.getprop_text)
                    out.append("__RC__=0")
            out.append("__BS_SEC_9F4A2C__BATTERY")
            out.append(self.bat_text)
            out.append("__RC__=0")
            out.append("__BS_SEC_9F4A2C__PROPS")
            out.append(self.props_text)
            out.append("__RC__=0")
            out.append("__BS_SEC_9F4A2C__CURCMD")
            out.append("-120000")
            out.append("__RC__=0")
            out.append("__BS_SEC_9F4A2C__SYSFS")
            for d in self.dirs:
                if "for d in " in cmd and d not in cmd.split("for d in ", 1)[1].split(";", 1)[0]:
                    continue
                out.append(f"__BS_DIR_9F4A2C__{d}")
                if d == "battery":
                    for k, v in self.battery_nodes.items():
                        out.append(f"{k}={v}")
                    out.append("batt_fcc=__MISSING__")
                else:
                    out.append("charge_full=__MISSING__")
            if "__BS_SEC_9F4A2C__OPLUS" in cmd:
                out.append("__BS_SEC_9F4A2C__OPLUS")
                out.append("__ABSENT__")
            out.append("__BS_END_9F4A2C__")
            return (0, "\n".join(out) + "\n", "")

        if "__BS_SET_9F4A2C__" in cmd:
            lines = [
                f"__BS_SET_9F4A2C__{ns}:{k}=null"
                for ns in ("secure", "global", "system")
                for k in ("battery_health", "battery_soh")
            ]
            return (0, "\n".join(lines), "")

        if "__BS_SVC_9F4A2C__" in cmd:
            lines = []
            for s in ("oplus_battery", "battery_health", "miui.battery", "vendor.battery"):
                lines.append(f"__BS_SVC_9F4A2C__{s}")
                if s == "oplus_battery" and self.vendor_soh_after_enum:
                    lines.append("battery_health: 2\nsoh: 94\n")
            return (0, "\n".join(lines), "")

        if "__BS_GREP_OK_9F4A2C__" in cmd:
            if not self.has_grep:
                return (0, "__BS_NO_GREP_9F4A2C__\n", "")
            if self.has_cycle_broadcast:
                return (0, "android.os.extra.CYCLE_COUNT=396\n__BS_GREP_OK_9F4A2C__\n", "")
            return (0, "__BS_GREP_OK_9F4A2C__\n", "")

        # Legacy per-command responses (Pro & Ultra fallback)
        if cmd == "getprop":
            if self.fail_getprop:
                return (1, "", "usb io error")
            return (0, self.getprop_text, "")
        if cmd == "dumpsys battery":
            return (0, self.bat_text, "")
        if cmd == "dumpsys batteryproperties":
            return (0, self.props_text, "")
        if cmd.startswith("cmd battery get -f current_now"):
            return (0, "-120000\n", "")
        if cmd.startswith("ls -1 /sys/class/power_supply/"):
            return (0, "\n".join(self.dirs) + "\n", "")
        if cmd.startswith("ls -1 /sys/class/oplus_chg/battery/"):
            return (1, "", "No such file")
        if "/sys/class/oplus_chg/battery" in cmd and "__ABSENT__" in cmd:
            return (0, "__ABSENT__\n", "")
        if "/sys/class/power_supply/" in cmd:
            if "__MISSING__" in cmd:
                if "/battery" in cmd:
                    lines = [f"{k}={v}" for k, v in self.battery_nodes.items()]
                    lines.append("batt_fcc=__MISSING__")
                    return (0, "\n".join(lines), "")
                return (0, "charge_full=__MISSING__\n", "")
            if "/battery/" in cmd:
                lines = []
                fields = (
                    "charge_full", "charge_full_design", "cycle_count", "battery_cycle",
                    "capacity", "voltage_now", "current_now", "temp", "status", "health",
                    "charge_counter", "present", "voltage_max_design", "voltage_min_design",
                    "batt_soh", "batt_fcc", "battery_fcc", "battery_soh", "battery_rm",
                    "design_capacity", "vbat_uv",
                )
                for f in fields:
                    lines.append(f"{f}={self.battery_nodes[f]}" if f in self.battery_nodes else f"{f}=__DENIED__")
                return (0, "\n".join(lines), "")
            return (0, "charge_full=__DENIED__\ntemp=__DENIED__\n", "")
        if "dumpsys activity broadcasts" in cmd:
            if "grep" in cmd:
                return (0, "CYCLE_COUNT=396\n", "") if self.has_cycle_broadcast else (1, "", "")
            if self.has_cycle_broadcast:
                return (0, "... android.os.extra.CYCLE_COUNT=396 ...\n", "")
            return (0, "... sticky broadcasts no cycle ...\n", "")
        if cmd.startswith("settings get "):
            return (0, "null\n", "")
        if cmd.startswith("dumpsys oplus_battery"):
            return (0, "battery_health: 2\nsoh: 94\n", "") if self.vendor_soh_after_enum else (0, "", "")
        if cmd.startswith("dumpsys "):
            return (0, "", "")
        if "dumpsys batterystats" in cmd:
            return (0, "  Estimated battery capacity: 5400 mAh\n  Learned battery capacity: 4720 mAh\n", "")
        return (1, "", "unsupported")

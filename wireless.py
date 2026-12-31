# SPDX-License-Identifier: GPL-3.0-only
"""Android wireless debugging using the SDK pairing client and a local ADB server."""
from __future__ import annotations

import ipaddress
import re
import secrets
import socket
import subprocess
import threading
import time
from dataclasses import dataclass

import charge

# Keep the user's pairing keys separate from phone assistants running as SYSTEM.
PORT = 15037
TLS = "._adb-tls-connect._tcp"
SERVICE = re.compile(r"^([a-zA-Z0-9_.-]{1,128})\s+_adb-(tls-pairing|tls-connect)\._tcp\.?\s+(\S+)")
ALIAS = re.compile(r"^[A-Za-z0-9_.-]{1,128}\._adb-tls-connect\._tcp\.?$")


class WirelessError(Exception):
    pass


class PairedOnly(WirelessError):
    """Pairing succeeded but the separate connection service is unavailable."""


def address(value):
    raw = value.strip().replace("：", ":")
    host, _, port = raw.rpartition(":")
    try:
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        if not re.fullmatch(r"[0-9a-fA-F:.]+(?:%[0-9]+)?", host):
            raise ValueError
        ip = ipaddress.ip_address(host)
        if ip.is_unspecified or ip.is_multicast or ip.is_loopback or str(ip) == "255.255.255.255":
            raise ValueError
        if not re.fullmatch(r"[0-9]{1,5}", port) or not 0 < int(port) <= 65535:
            raise ValueError
    except ValueError:
        raise WirelessError("请填写手机显示的 IP 和端口，例如 192.168.1.8:37123。") from None
    return f"[{ip}]:{int(port)}" if ip.version == 6 else f"{ip}:{int(port)}"


def is_wifi(serial):
    if ALIAS.fullmatch(serial):
        return True
    if ":" in serial:
        try:
            return address(serial) == serial
        except WirelessError:
            pass
    return False


@dataclass(frozen=True)
class Service:
    name: str
    pairing: bool
    endpoint: str

    @property
    def host(self):
        return self.endpoint.rsplit(":", 1)[0]


def parse_services(text):
    result = []
    for line in text.splitlines():
        match = SERVICE.match(line.strip())
        if match:
            name, kind, addr = match.groups()
            try:
                item = Service(name, kind == "tls-pairing", address(addr))
            except WirelessError:
                continue
            if item not in result:
                result.append(item)
    return result


def qr_credentials():
    return "studio-" + secrets.token_hex(6), secrets.token_hex(10)


def qr_matrix(name, secret):
    import segno
    qr = segno.make_qr(f"WIFI:T:ADB;S:{name};P:{secret};;", error="m")
    return list(qr.matrix_iter(border=4))


def active():
    # Do not launch the wireless server during an ordinary USB scan.
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=.08):
            return True
    except OSError:
        return False


class Client:
    def __init__(self, exe, stop=None):
        if not exe:
            raise WirelessError("找不到 ADB，请检查内置平台工具。")
        self.stop = stop or threading.Event()
        self.adb = charge.Adb(exe, cancel_event=self.stop, server_port=PORT)

    def pause(self, delay=0):
        if self.stop.wait(delay):
            raise WirelessError("已取消操作。")

    def services(self):
        rc, out, err = self.adb.run(["mdns", "services"], timeout=5)
        self.pause()
        if rc or "unknown command" in (out + err).lower():
            raise WirelessError("无线发现不可用，请使用配对码或手动连接，并检查 ADB 版本与防火墙。")
        return parse_services(out)

    def all_devices(self):
        """本机 15037 服务当前看到的全部设备（含被该服务独占接管的 USB 手机）。"""
        rc, out, _ = self.adb.run(["devices", "-l"], timeout=5)
        self.pause()
        if rc:
            raise WirelessError("无线 ADB 未响应，请检查本机 15037 端口是否被占用。")
        return [dict(d, server_port=PORT) for d in charge._parse_adb_devices_output(out)]

    def devices(self):
        return [d for d in self.all_devices() if is_wifi(d["serial"])]

    def discover(self):
        devices = self.devices()
        try:
            services = self.services()
            if not services and not devices:
                self.pause(.85)  # mDNS cache starts empty on a cold launch.
                services = self.services()
        except WirelessError:
            if not devices:
                raise
            self.pause()
            services = []
        return services, devices

    def _pair(self, endpoint, secret):
        # No pairing secret in argv, messages, history, files or diagnostic logs.
        try:
            rc, stdout, stderr = self.adb._execute(
                self.adb._base() + ["pair", endpoint], 20,
                stdin_data=(secret + "\n").encode("ascii"))
        except (OSError, subprocess.TimeoutExpired):
            raise WirelessError("配对超时或 ADB 不可用。请保持手机配对窗口开启，重试一次。") from None
        self.pause()
        reply = charge._decode_adb(stdout + stderr)
        if rc or "successfully paired" not in reply.lower():
            if "unknown command" in reply.lower():
                raise WirelessError("当前 ADB 版本不支持配对，请使用内置平台工具。")
            raise WirelessError("配对失败。请重新打开手机配对窗口，核对配对端口和新配对码，保持同一 Wi-Fi。")
        guid = re.search(r"guid=([A-Za-z0-9_.-]+)", reply)
        return guid[1] if guid else ""

    def pair_code(self, endpoint, code, progress):
        endpoint = address(endpoint)
        if not re.fullmatch(r"[0-9]{6}", code):
            raise WirelessError("请输入手机配对弹窗中的六位数字。")
        return self._finish_pair(endpoint, code, progress)

    def pair_qr(self, name, secret, progress):
        end = time.monotonic() + 120
        while time.monotonic() < end:
            for service in self.services():
                if service.pairing and service.name == name:
                    progress("已扫码，正在通过 ADB 配对…")
                    return self._finish_pair(service.endpoint, secret, progress)
            self.pause(.85)
        raise WirelessError("二维码已过期。请刷新二维码，或改用配对码。")

    def _finish_pair(self, endpoint, secret, progress):
        guid = self._pair(endpoint, secret)
        progress("配对成功，正在查找手机的连接端口…")
        host = endpoint.rsplit(":", 1)[0]
        try:
            for _ in range(8):
                devices = self.devices()
                if guid:
                    for d in devices:
                        if d["state"] == "device" and d["serial"].rstrip(".") == guid + TLS:
                            return d["serial"]
                matches = [s for s in self.services() if not s.pairing and s.host == host
                           and s.endpoint != endpoint and (not guid or s.name == guid)]
                if len(matches) == 1:
                    return self.connect(matches[0].endpoint, matches[0].name)
                self.pause(.7)
        except WirelessError:
            self.pause()
        raise PairedOnly("配对已成功。请返回手机「无线调试」主页，填写「IP 地址和端口」完成连接。")

    @staticmethod
    def match(devices, endpoint, name=""):
        for d in devices:
            if d["state"] == "device" and (d["serial"] == endpoint or
                    (name and d["serial"].rstrip(".") == name + TLS)):
                return d["serial"]
        return ""

    def connect(self, endpoint, name=""):
        endpoint = address(endpoint)
        if not name:
            try:
                name = next((s.name for s in self.services() if not s.pairing and s.endpoint == endpoint), "")
            except WirelessError:
                self.pause()
        online = self.match(self.devices(), endpoint, name)
        if online:
            return online
        rc, out, err = self.adb.run(["connect", endpoint], timeout=15)
        self.pause()
        detail = (out + err).lower()
        # ADB can exit with code 0 after reporting a refused connection.
        for attempt in range(10):
            serial = self.match(self.devices(), endpoint, name)
            if serial:
                return serial
            if rc or "refused" in detail or "10061" in detail:
                break
            self.pause(.35)
        if "auth" in detail or "pair" in detail:
            raise WirelessError("手机尚未授权这台电脑。请重新配对，并在手机上确认授权。")
        if "10061" in detail or "refused" in detail:
            raise WirelessError("手机拒绝连接。请改用无线调试主页的连接端口，开关重启后端口可能变化。")
        raise WirelessError("没有检测到目标手机上线。请核对连接端口、同一 Wi-Fi 和路由器的设备隔离设置。")

    def disconnect(self, serial):
        if not is_wifi(serial) or serial not in {d["serial"] for d in self.devices()}:
            raise WirelessError("该无线设备已不在列表中，请刷新。")
        self.adb.run(["disconnect", serial], timeout=6)
        for _ in range(6):
            self.pause(.2)
            if not any(d["serial"] == serial for d in self.devices()):
                return True
        raise WirelessError("设备仍然在线。请在手机上关闭「无线调试」以结束连接。")

